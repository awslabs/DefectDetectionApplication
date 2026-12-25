# Requirements Document

## Introduction

DDA cannot run the vision-language model Rainier-VL-2B-MTP (`Denali-AI/Rainier-VL-2B-MTP` on Hugging Face) today, on any build target and through any existing path. The model is not a model file for an engine that DDA has. It ships its own inference engine and an HTTP server with an OpenAI-style chat route, vLLM does not register its architecture, its weights are a raw PyTorch checkpoint, and its pinned Python stack (`torch==2.10.0`, `transformers==5.5.4`) conflicts with the backend's on JetPack 6 and on JetPack 7. Its answers are also of kinds that DDA's on-device VLM path cannot show: masks, boxes and an anomaly score beside a verdict and a caption.

This document states the requirements for the design of a **managed engine** for this model. The LocalServer verifies the model's files, starts the model's own server beside its backend, watches it, talks to it over loopback, stops it, and brings its results to the operator. The Portal registers, packages, publishes and deploys the model. The document states requirements and designs nothing. Where the owner has not decided, a requirement is written as far as it holds without the decision, and the decision is listed under "Open Decisions" at the end. No mechanism is chosen here that the owner has not chosen.

The requirements rest on four working records of 2026-12-23 and 2026-12-24: an investigation of what the model needs, a plan for a device test, the results of that test on one JetPack 6 device, and an investigation of what stopped that test. A later pass on 2026-12-25 brought the document up to date with three more records of that day and with four decisions of the owner, S5 to S7 and D7 to D10 below. The state on 2026-12-25, in short:

- **JetPack 6 is no-go as tested.** The test loaded no model. Its one load attempt met a standstill of the GPU's power management, which lasted until the device was rebooted. The cause is confirmed from NVIDIA's published driver source, without a reproduction: a defect of the platform's GPU driver, which any process that keeps the GPU open can meet (Requirement 19).
- **On JetPack 6 the driver's powering down of an idle GPU, Railgating, is to be switched off at every start of a station.** That is a recommendation which the owner took on 2026-12-25 (D8). A second test on the same device measured what the driver's switch does at rest: with Railgating off the GPU's runtime suspend stops, and the module draws about 0.5 W more. That test loaded no model and provoked nothing, so it does not show that the standstill cannot come with Railgating off (Requirement 19).
- **JetPack 7 is not tested.** The test is prepared and has not run.
- **Every figure of the engine is missing for both targets:** the start time, the memory, the times of the tasks, and what the answers contain. The section "What waits for a test or for work in flight" names each figure and the criterion that takes it.

### Sources, and how each criterion is marked

| Label | Record | What it read or measured |
| --- | --- | --- |
| S1 | The investigation of 2026-12-23 | DDA at an older commit that is not on `main`, and `origin/main` at `057dedd4` for what `main` adds. The model card, and the model's code, configuration and documentation in a copy whose engine and server files are byte-identical to upstream at `a56fc25a`. Nothing of the model was run. |
| S2 | The test plan of 2026-12-23, revised on 2026-12-24 | `origin/main` at `057dedd4`. Upstream at `a56fc25ae3da0b304af0927bc95e8b79044a8cb6`. The pinned wheels, `transformers` 5.5.4 and Triton's source, read as data. Nothing was run on a device. |
| S3 | The results of the device test of 2026-12-24 on JetPack 6 | One Jetson AGX Orin with L4T R36.5.0 and kernel 5.15.185, which ran a LocalServer `arm64JP6` with three vision models loaded. |
| S4 | The investigation of 2026-12-24 into the standstill | NVIDIA's published `nvgpu` driver source at tag `jetson_36.5` (`a4145c7b`), the published driver module of L4T 36.5.0, NVIDIA's kernel tree at tag `jetson_36.5` (5.15.185), DDA on `origin/main` at `750e4ccd`, and the evidence of S3. Nothing was tried on a device. |
| S5 | The results of the Railgating test of 2026-12-25 on JetPack 6 | The Jetson AGX Orin of S3, a developer kit, with the same L4T R36.5.0 and kernel 5.15.185, in a later boot. It ran a LocalServer `arm64JP6` with three models `READY`, two of them on the GPU, and nobody asked it for an inference. Three spans of 15 minutes: the driver's switch on, as the device had it, then off, then on again. No load was made and nothing was provoked. |
| S6 | The report of 2026-12-25 on a fix for DDA's own reads of the GPU's file `load`, pull request #254 | The branch of the fix, one commit on `main` at `750e4ccd`, with the results of its tests as its commit records them; the Steering; and the pull request as GitHub showed it when the report was written. Nothing was run on a device, and no LocalServer was built from the branch. |
| S7 | The task statement of 2026-12-25 for a rule that is added to pull request #254 | It states the rule and the bounds within which the rule is built. It orders work and reports none: when this document was brought up to date, the rule was being written. |
| B | `main` at `750e4ccd`, the base commit of this document | Read for this document where a source read an older commit, and for the Steering. |

S1 to S7 are working records that are kept beside the checkout under `.agents/tasks/`, which the repository does not track: `DefectDetectionApplication-investigate-rainier-vl-support-2026-12-23/report.md` (S1), `DefectDetectionApplication-plan-rainier-vl-device-test-2026-12-23/test-plan.md` (S2), `DefectDetectionApplication-run-rainier-vl-device-test-jp6-2026-12-24/results.md` (S3), `DefectDetectionApplication-investigate-orin-gpu-standstill-2026-12-24/report.md` (S4), `DefectDetectionApplication-orin-railgating-test-2026-12-25/results.md` (S5), `DefectDetectionApplication-fix-load-watchdog-gpu-read-2026-12-25/report.md` (S6) and `DefectDetectionApplication-load-watchdog-self-heal-hold-2026-12-25/brief.md` (S7).

A reference names the source and its section. "S1 3.5 gap 3" is the third gap of the table in section 3.5 of S1. "S2 8.2 (4)" is the fourth requirement of section 8.2 of S2, counted in its order, as S3 6.1 counts them. "S2 8.1 row 7" is the seventh question of the table in section 8.1 of S2, and "S3 3 row 7" is its answer in section 3 of S3. "S3 N1" to "S3 N10" are the learnings of section 6.2 of S3. "S4 2.10 (6)" is the sixth candidate of section 2.10 of S4. In the same way a number in round brackets is the item of that number in a numbered list: "S1 6 (6)" is the sixth decision of section 6 of S1, "S2 9.3 (3)" the third point of section 9.3 of S2, "S3 7 (6)" the sixth proposal of section 7 of S3, and "S4 4 (2)" the second recommendation of section 4 of S4. S2 gives the points of its section 11 numbers of its own, with the letters T and D. "S2 11.3 T5" is its point T5. One of its decisions is written "S2 11.2, its decision D5", because D1 to D10 without a source are the owner's decisions in this document. S5 and S6 are cited by section alone: "S5 2.6" is section 2.6 of S5. S7 has no numbered sections and is cited as a whole.

Each acceptance criterion ends with what it rests on and with its state.

**Rests on** names one or more of:

- a **decision** of the owner, D1 to D10 below;
- a **measurement** of S3 or of S5, on the kind of device that the table names;
- a **reading** of source that was not run: the model's code and card, DDA's code, a package read as data, NVIDIA's driver and kernel source, or a public document;
- an **inference** from those. Nothing was run to try it.

**State** is one of:

- **decided**: the owner decided it, in words or as a rule of the repository;
- **decided as read**: the owner's words are read in a way that the owner has not confirmed in words. The State names the open decision that asks for the confirmation;
- **decided on a recommendation**: the owner took a recommendation that was put to them. The owner's answer covers a whole list of open points and does not word this one, so the decision has the words of the question and of the recommendation, and not the owner's own. D8 to D10 are of this kind;
- **confirmed on JP6**, or **confirmed in part on JP6** with the part named: the JetPack 6 test confirmed it. No criterion is confirmed on JetPack 7. For that target a confirmed criterion is a candidate until the JetPack 7 test (W1) fills it in;
- **candidate**: written from a reading or an inference, and not tried on a device;
- **open**: it waits for a decision of the owner (O1 to O16, of which O8 is decided since 2026-12-25 and is D8) or for a test or work in flight (W1 to W5), and is written as far as it holds without it.

Where a part of a criterion waits, its State names what it waits for by its label, O1 to O16 or W1 to W5, whatever the first word of the State is. In the same way a State names a test that has run, where the criterion has a figure from it. W2 is such a test. A confirmed criterion names W1 only where a figure of the last table feeds it: for the others, what the line on confirmed criteria says of JetPack 7 holds without being repeated. The tables at the end and the criteria name each other alike. A row names a criterion where the State of that criterion names the row's label, and a whole requirement where the **Targets** line of that requirement names it.

The paragraphs "Known so far" under a requirement hold facts, each with its source and with the word measured, read or inferred.

### Owner decisions honoured (D1 to D10)

The owner's words, with the question that each answered. The working records call the owner the user, and the one who puts the questions and the recommendations to the owner the orchestrator. D7 to D10 were added on 2026-12-25.

- **D1, the targets.** "devices: just jp6 adn 7". The targets are `arm64_jp6` and `arm64_jp7`.
- **D2, the scope.** "full results". The choice that was offered was "demo, verdict in workflows, or full results with Portal deployment". It is read as the third: every result of the model reaches the operator, and the Portal manages the deployment. The owner was told this reading and has not corrected it (O2).
- **D3, the baseline.** "main".
- **D4, access from another host.** "I would like a way to wrap some sort of non localhost token or auth on it as well when being accessed remotely." Asked who calls from another host, the owner answered "other stations". The mechanism is open (O1).
- **D5, the model.** "current upstream": the files of `Denali-AI/Rainier-VL-2B-MTP`.
- **D6, beside a loaded vLLM model on the same device.** "not necessarily". It is not a requirement.
- **D7, where this document lives.** "spec branch until it is fully implemented". The question was whether the document should be pushed as a spec branch or as a pull request, or be kept local. It is read as: the spec stays on its branch, `spec/rainier-vl-engine-support`, and goes to `main` only when the feature is fully implemented.

D8 to D10 rest on one answer of the owner. On 2026-12-25 the orchestrator listed the points that were open with the owner, and the owner answered the list with "rec all". It is read as: the owner takes the orchestrator's recommendation on every open point. So each of the three is a recommendation that the owner accepted, in the orchestrator's words, and is not the owner's own wording of the point. Where a criterion states one of them, its State says "decided on a recommendation".

- **D8, Railgating on JetPack 6.** The question was: "Do you want railgating off on JP6 stations as a requirement, at about half a watt idle, or the risk accepted?" The recommendation was the first: Railgating off at every start of a JetPack 6 station is a requirement (Requirement 19.2). Until 2026-12-25 this was the open decision O8. Two things are not decided with it. What carries the write is the design's choice, for which S5 names three candidates. And the decision is of JetPack 6 stations, so whether the same is done on JetPack 5 devices stays open (O16).
- **D9, no restart of the backend for a stalled load while the GPU's file `load` gives no answer.** The point was whether a restart of the backend by the Load_Watchdog during a Standstill is wanted, which the fix of pull request #254 makes possible (S6 5 and 10.2). The recommendation, in the words in which it was put to the owner: "I'd add a rule to this pull request that holds self-heal back while the GPU's file gives no answer." The rule is being added to that pull request (Requirement 19.6, W3).
- **D10, the check on a device before pull request #254 is merged.** The point was the check on a real device that the Steering asks for, which the fix has not had: whether it is made before the merge, on which Jetson variants, and from a component that was built and deployed or first by a hot-patch (S6 10.1). The recommendation was: on the JetPack 6 device, from a built and deployed component (W3).

Three statements of the owner are not decisions for the product:

- For the device test alone, the owner allowed the test devices to run the model repository's code and to unpickle its weights after a checksum check, and decided how the test's files reached the devices. Whether DDA may do so in production is open (O4), and so is where the files come from in production (O3).
- The owner named a third device, a laptop with an NVIDIA GPU on arm64, as a "3rd test device". Whether it is also a target of support is not said (O12).
- After the standstill on JetPack 6 the owner wrote: "I can upgrade to JP 7.2.x and it may be fixed." Which device is meant is not said, and it is not a decision about the targets (O9).

### Where a later source corrects an earlier one

The later source holds. The criterion that is touched says so.

| Earlier | Later | What holds | Where |
| --- | --- | --- | --- |
| S3 N1: the start of an engine can stop the GPU's power management of the whole device. | S4 1, 2.6 and 2.10 (1) | The risk belongs to the platform. Any process that keeps the GPU open can meet it, whenever any user of the GPU lets the GPU go idle. Nothing in the cycle belongs to an engine start. | Requirement 19.1 |
| S3 5.3 and N1: the test's `tegrastats` woke the GPU once a second, so nothing should read `tegrastats` or the GPU's file `load` during a load. | S4 1, 2.4 and 2.10 (9) | Refuted. A read of `load` returns 0 and touches no power state when the GPU is off. `tegrastats` was caught by the standstill and did not cause it. Polling is forbidden only in a thread that must not hang. | Requirements 19.6 and 19.9 |
| S3 5.3: the suspend and the page fault both ran on one CPU. | S4 1 and 2.5 | That is not a coincidence which is needed. The suspend's worker runs on the CPU on which a user of the GPU set the idle timer, and the page allocator's drain goes to every CPU that holds spare pages. | Requirement 19. No criterion rests on the CPU. |
| S3 5.2 and 5.3: transparent huge pages set to `always` came together with the other conditions. | S4 1 and 2.5 | `always` is the kernel's default in this release and is not the point. The fault that stood still was one that may reclaim memory directly: a fault in a region that a library had marked for huge pages. | Requirement 19.3 |
| S3 5.4 and N8: whether the rights of the test's container play a part is not known. | S4 2.5 | They play no part, by the source. A privileged container is exposed in the same way. | Requirements 8.4 and 19.12 |
| S3 4: the design has no tested way around the standstill. | S4 2.10, and S5 2.2 and 3 | The source gives a way, Railgating off. S5 tried it at rest, on the device of S3: with Railgating off no runtime suspend ran. It provoked nothing, so it does not show that the Standstill cannot come with Railgating off. | Requirements 2 and 19.2 |
| S3 N2 and N3: rules for health and for a stop, inferred. | S4 2.10 (6) and (7) | Confirmed from the source. New: DDA itself reads the GPU's file `load`. | Requirements 9.5 and 19.6 |
| S4 1 and 2.6: on the test device the GPU is woken and suspended about once a minute at rest, which makes about 100,000 suspends in the 70.9 days before the test. | S5 2.1 and 3 | That rate was of one boot and is not a rate of the device. In the next boot the GPU woke 41 times in 23.7 hours by the driver's count, and not once in the 2 hours 24 minutes before the Railgating test switched Railgating off, or in the span after it was on again. Why the two boots differ is not known. | Requirement 19, "Known so far" |
| S1 3.3: in the copy that S1 read, the smoke test and the Python API cannot import, and upstream's changed files were unread. | S2 4.4 | S2 read current upstream. The pins are unchanged, and three files that upstream added make the smoke test and the Python API importable (inferred). | Requirement 2, "Known so far" |
| S1 3.5 gap 9: the store pins SHA-256 before `torch.load`, with the manifest in view. | S2 4.3 | The manifest lists 13 files, among them 6 of the 16 files under `weights/`. Three pickled projector files that the server loads are not in it. The check covers every file. | Requirement 4.1 |
| S2 8.2 (16): the engine's `torch` finds its CUDA libraries through `LD_LIBRARY_PATH` or the loader's cache. | S3 6.1 (16) | Narrowed for JetPack 6. 15 of the 17 library names are in the loader's cache of the image. The variable served two: the directory of cuDSS and the driver's library. | Requirement 5.8 |
| S2 8.2 (4): the files are checked before a load. | S3 6.1 (4) and S4 2.10 (5) | An addition. The copy and the check of 12.5 GB left 588 MiB of free memory, and short free memory makes the standstill more likely. | Requirements 4.6 and 19.5 |
| S1 3.1.3: the vLLM architecture gate allows `arm64_jp6` and `arm64_jp7` only. | B | On `main` at `750e4ccd` the list of vLLM architectures also holds `arm64_nvidia`, whose component is built from the JetPack 7 image inputs. | Requirement 20.4 |

### What is still to come

When this document was written, three things were in flight: the device test on JetPack 7 (W1), a small test on the JetPack 6 device with the GPU driver's Railgating switched off (W2), and a fix for DDA's own reads of the GPU's file `load`, as a pull request (W3). The pass of 2026-12-25 filled in what has happened since:

- **W2 ran** (S5). Requirement 19 has what it measured and what it does not show. The owner has since taken the recommendation for Railgating off on JetPack 6 stations (D8), so the open decision O8 is closed.
- **W3 is pull request #254, open and not merged** (S6). A further rule is being added to it (D9, S7), and a check on the JetPack 6 device comes before its merge (D10).
- **W1 is prepared and has not run.** Its gate, which stood before the first contact with the device, is open since 2026-12-25.
- **The owner decided where this document lives** (D7).
- **Nothing else was decided.** In particular the owner has not said which device the remark about an upgrade to JetPack 7.2 means (O9).

W1 and W3 are still in flight. The section "What waits for a test or for work in flight" says what waits for each, so that a later pass can fill it in.

### Out of scope

- **Every Target_Architecture other than `arm64_jp6` and `arm64_jp7`** (D1). S1 3.6 found: for JetPack 5 no build of `torch` 2.10.0 exists for CUDA 11.x; the CPU targets have no NVIDIA GPU, which the model requires; `x86_64_nvidia` is a candidate only on a device with a GPU of the Ampere generation or newer with 8 GB, and is untested. The third test device is O12. On `main` an Orin on JetPack 7.2 gets no recorded Target_Architecture, so it is a device of neither target (O9).
- **Running the model beside a loaded vLLM model as a requirement** (D6).
- **The other ways to add support that S1 5 compares:** a server started by hand and called from a custom node, an OpenAI-style endpoint outside DDA as a model source, a port of the model to vLLM, and an export of the model's vision-only defect head to ONNX.
- **The model's accuracy on the owner's parts.** No test measured accuracy.
- **The OCR add-ons of the model's repository,** until O6 is decided.
- **How Sign_In works for the rest of the device API.** A vision model's component does not load its model by itself on a device with Sign_In on (`docs/multi-runtime-inference.md`). This feature must not share that limit (Requirement 16.4) and does not remove it for vision models.
- **A changed NVIDIA driver.** DDA does not ship one (O13).
- **Any implementation, build or deployment.** This document changes no code.

## Glossary

- **DDA**: The Defect Detection Application.
- **Owner**: The person who decides for the product.
- **LocalServer**: The DDA device component `aws.edgeml.dda.LocalServer.<variant>`: a backend container and a frontend container that Docker Compose starts under Greengrass.
- **Portal**: The Edge CV Portal (`edge-cv-portal/`).
- **Target_Architecture**: A device's recorded DDA architecture, which the deployment gates match by its exact name.
- **JP6_Target**: `arm64_jp6`. Its LocalServer is `aws.edgeml.dda.LocalServer.arm64JP6`, built from `src/backend/Dockerfile.jp6` with CUDA 12.6. The backend's Python is 3.10. The GPU class is Orin, compute capability 8.7.
- **JP7_Target**: `arm64_jp7`. Its LocalServer is `aws.edgeml.dda.LocalServer.arm64JP7`, built from `src/backend/Dockerfile.jp7` with CUDA 13.0. The backend's Python is 3.11. The GPU class is Thor, compute capability 11.0. On `main` the setup records this architecture for a Jetson Thor on JetPack 7, which is L4T R38, or R39 from JetPack 7.2 (`README.md`, section 7.6).
- **Model**: Rainier-VL-2B-MTP, the Hugging Face repository `Denali-AI/Rainier-VL-2B-MTP`.
- **Bundle**: The files of the Model's repository: its code (`code/`, `serve/`), its weights (`weights/`), its settings (`hyperparameters/`), `MANIFEST.json` and `requirements.txt`.
- **Base_Models**: `google/siglip-so400m-patch14-384` and `Zyphra/Zamba2-1.2B`, which the Model's loader loads before it loads the Bundle's weights over them.
- **Model_File_Set**: The Bundle and the two Base_Models.
- **Model_Revision**: The commit of each of the three repositories of the Model_File_Set.
- **Model_Store**: The place on a device that holds the verified Model_File_Set.
- **Engine**: The Model's own inference engine and server: `serve/engine_shim.py` with the packages under `code/`.
- **Engine_Process**: One running Engine.
- **Engine_Environment**: The Python environment and the shared libraries that the Engine runs with.
- **Engine_Runtime**: The part of the LocalServer, new with this feature, that verifies the Model_File_Set and starts, watches, serves and stops the Engine.
- **Chat_Route**: `POST /v1/chat/completions` of the Engine.
- **Task**: One of `detect`, `seg`, `od`, `anomaly` and `caption`, chosen by a tag at the start of the prompt.
- **Verdict**: The answer of `detect`: `answer`, which is "yes", "no" or null, with `p_yes`.
- **Adapter**: The part of the Engine_Runtime that makes the Engine's request from a DDA request, and DDA results from the Engine's answer.
- **Text_Generation_API**: The device endpoints `GET /text-generation/models`, `POST /text-generation/{model_name}/generate` and `POST /text-generation/{model_name}/generate-stream` (`src/backend/endpoints/text_generation.py`).
- **LLM_Inference_Node**: The workflow node type `llm_inference` ("VLM/LLM Inference").
- **Model_State**: One of `STAGED`, `LOADING`, `READY`, `FAILED`, `UNLOADED` and `UNKNOWN`, as `src/backend/vllm_runtime/manager.py` defines them.
- **Model_Component**: The Greengrass component that the Portal publishes for a registered Model.
- **Jetson_Index**: The wheel index `https://pypi.jetson-ai-lab.io`, with `jp6/cu126` for JetPack 6 and `sbsa/cu130` for JetPack 7.
- **Decode_Tier**: The decode path that the Engine gets. The fast path of the language model is assembled only when all five of its kernels are present. The lowest tier is the one that the Engine calls `FALLBACK`.
- **Kernel_Cache**: The directory in which Triton, the GPU kernel compiler, keeps the modules that it compiles at first use.
- **Sign_In**: The two forms of sign-in of the device API: local login and token authentication.
- **Remote_Caller**: A caller of a device's API from another host. By D4 it is another station.
- **Remote_Front**: Whatever authenticates a Remote_Caller before a request reaches the Engine_Runtime. Which front is open (O1).
- **Standstill**: The state of a JetPack 6 device in which a runtime suspend of the GPU does not finish.
- **Railgating**: The GPU driver's powering down of the GPU after idleness, switched by the driver's file `railgate_enable`.
- **GPU_Power_Status**: The file `power/runtime_status` of the GPU device.
- **GPU_Load_File**: The GPU driver's file `load`.
- **Load_Watchdog**: `src/backend/dda_triton/load_watchdog.py`.
- **Device_Validation**: A recorded run on a real device of a target. Two kinds occur, and a criterion that means one of them names it.
- **Bundle_Validation**: The Device_Validation that runs the unmodified Bundle beside an installed DDA, as S2 plans it and as S3 ran it on JetPack 6. W1 and W4 are of this kind.
- **Feature_Validation**: The Device_Validation of the feature as it is built and deployed, which the Steering asks for before a commit. W5 is of this kind.
- **Steering**: `.kiro/steering/builds.md`.

## Requirements

Which requirements hold for which target:

| Holds for | Requirements |
| --- | --- |
| JetPack 6 and JetPack 7 | 1 to 5, 8 to 18, 20 to 23 |
| JetPack 6 only | 6, and 19 without its criterion 13. The criteria 10.3, 11.3, 21.3 and 23.4, and the second sentence of 22.3. Criterion 19.10 extends six criteria of Requirement 19 to JetPack 5 devices, which are no target of this feature |
| JetPack 7 only | 7, and criterion 19.13 |

### Requirement 1: Targets and Scope of Support

**User Story:** As the owner of DDA, I want the Model supported on the two targets I named, with all of its results and with deployment through the Portal, so that the design spends no work on a target or a scope that I did not choose.

**Targets:** JetPack 6 and JetPack 7.

#### Acceptance Criteria

1. THE feature SHALL support the Model on the JP6_Target and on the JP7_Target, and on no other Target_Architecture. [Rests on: decision D1. State: decided. Two open decisions ask whether the targets change: O9 and O12.]
2. THE feature SHALL bring every result of the Model to the operator: the Verdict of `detect`, the text of `caption`, the masks of `seg`, the boxes of `od`, and the mask and the anomaly score of `anomaly`. [Rests on: decision D2. State: decided.]
3. THE Portal SHALL register, package, publish and deploy the Model (Requirement 16). [Rests on: decision D2 as it was read. The owner was told the reading and has not corrected it. State: decided as read. O2 asks for the confirmation.]
4. THE design SHALL take `main` as its baseline. The sources read DDA at the commits that the Introduction names, one of them not on `main`, and THE design SHALL read a cited file again at the commit that it starts from. [Rests on: decision D3; inference for the second sentence, because S1, S2 and S4 read three different commits. State: decided.]
5. THE Model SHALL be the current upstream repository `Denali-AI/Rainier-VL-2B-MTP`, at a Model_Revision that is recorded (Requirement 3.1). [Rests on: decision D5. State: decided.]
6. THE feature SHALL NOT require that the Model runs while a vLLM model is loaded on the same device. THE design SHALL state what the Engine_Runtime does when a load of one is requested while the other is loaded. [Rests on: decision D6 for the first sentence; inference for the second, from S1 3.5 gap 3: on a Jetson the memory is shared with vLLM and the vision models. State: decided for the first sentence. Open for the second, which waits for the memory figures of W1 and W4.]
7. THE Engine SHALL be the Model's own inference engine and server as the Model_Revision ships them, managed by the LocalServer. THE feature SHALL NOT port the Model to vLLM, serve it through the embedded Triton runners or the llama.cpp engine, or export a part of it. [Rests on: reading, S1 3.4, 4 and 5: no engine that DDA has can load the Model, and its own engine is the only tested way to run it; decision D2, which among the ways that S1 5 compares only a managed engine meets. State: decided as read: the owner chose the scope after S1 had recommended a managed engine, and did not name the way in words. O2 asks for the confirmation. How the Engine_Environment is packaged is open (O7).]
8. IF the design changes a file of the Bundle, or puts a program of its own in front of the Engine inside the Engine_Process, THEN THE design SHALL say which file or program, why, and how what runs is still verified against the Model_Revision (Requirement 4). [Rests on: inference, from S2 4.3 (the check compares every file with upstream's listing), S2 8.2 (19) (no variable names the path of the background references) and S2 9.3 (3) (the server takes no key). State: candidate.]
9. THE design SHALL state the order in which the feature is delivered. S1 5 recommends one target first, with the Verdict and the caption as the first results; then registration, packaging, publishing and the deployment gate in the Portal; then masks, boxes and the anomaly score in the results, with the settings for a line. [Rests on: reading, S1 5, a recommendation. The owner has not decided an order. State: candidate.]

### Requirement 2: Go or No-Go per Target

**User Story:** As the owner, I want a target offered only after the Model has loaded and answered on a device of that target, so that no station is offered a model that does not run there.

**Targets:** JetPack 6 and JetPack 7. The state differs: JetPack 6 is no-go as tested, and JetPack 7 is not tested. Whether JetPack 6 stays a target is O9.

**Known so far.**

- JetPack 6 is no-go as tested (measured, S3 4). The test has no pass and no fail of the Model. The Bundle's smoke test printed five lines and no verdict, so no load of the Model on the device completed and nothing was generated. The one load attempt met the Standstill of Requirement 19.
- Before that the test showed (measured, S3 3): the pinned stack installs from prebuilt wheels with no compile; `torch` 2.10.0 answers queries about the GPU from a container that is not privileged and has no network; every shared library resolves once cuDSS is added; and the Engine has its lowest Decode_Tier.
- What would turn the no-go into a go (S3 4): a second Bundle_Validation in which the smoke test passes and the loaded Model fits. The owner has not asked for one (O10). The second ground of the no-go was that the design had no tested way around the Standstill. S4 gives a way, Railgating off, and the owner has made it a requirement (D8, Requirement 19.2). A test on the same device, W2, tried it at rest: with Railgating off no runtime suspend ran (measured, S5 2.2). That test loaded no Model and provoked nothing, so it does not show that the Standstill cannot come with Railgating off (S5 3).
- The test ran on a LocalServer build that differs from `main` of that day in one of the files that define the JetPack 6 image, `src/backend/Dockerfile.jp6`, in the pinned versions of the image's Ubuntu packages. So the results stand for `main`'s JetPack 6 image up to those package versions (measured for the difference, inferred for what it means; S3 4).
- With the files of current upstream the smoke test can import, which it could not in the older copy that S1 read (inferred, S2 4.4, which corrects S1 3.3).
- The JetPack 7 test is prepared and has not run (W1).

#### Acceptance Criteria

1. THE feature SHALL offer the Model for a target only after a Bundle_Validation on a device of that target in which the Bundle's smoke test passes and the loaded Model fits the device's memory with DDA's vision models loaded. The Feature_Validation of Requirement 22.1 comes on top of it and does not stand in for it. [Rests on: reading, S1 5 ("Stop for any target where the smoke test fails or memory does not fit"), S2 2 (the test runs beside the device's vision models, with no vLLM model loaded) and S2 1 (the test of the Bundle is not the device check that the Steering asks for); measurement, S3 4. State: open. JP6 is no-go as tested. It waits for O10 and W4. For its second ground the way is decided (D8), and W2 tried it at rest: no runtime suspend ran with Railgating off (S5 2.2). Under a load of the Model it is not tried, which waits for W4 as well. JP7 waits for W1.]
2. WHEN a Device_Validation of either kind passes on a target, THE design SHALL record the Model_Revision, the LocalServer build, the Decode_Tier that the Engine reached, and the figures of the table under "What waits for a test or for work in flight". [Rests on: inference, from S3 2 (every result belongs to one commit of upstream, which can move) and S3 4 (the build that the test ran against). State: candidate.]
3. IF a target passes only on the lowest Decode_Tier, THEN THE feature SHALL say so wherever it offers the Model for that target, with the measured time of a request. [Rests on: measurement, S3 3 row 3 and S3 N4; inference, S3 4: a go with the wheels of today would be a go for the Engine's slowest decode path. State: open. Which tier the Engine reaches on JetPack 7 waits for W1. On JetPack 6 the time of a request on the lowest tier is not measured (W4), and O11 decides whether that tier is enough.]

### Requirement 3: Model Files: Revision, Source and Transport

**User Story:** As a device operator, I want the Model's files to reach a device complete, from a source that the owner has approved, so that a deployed model loads without a manual copy.

**Targets:** JetPack 6 and JetPack 7.

**Known so far.**

- The Model needs three file sets (read, S2 4.1; downloaded and verified in the test, measured, S3 2):

  | File set | Revision that the test used | Files | Bytes |
  | --- | --- | --- | --- |
  | The Bundle, `Denali-AI/Rainier-VL-2B-MTP`, gated | `a56fc25ae3da0b304af0927bc95e8b79044a8cb6` | 83 | 4,124,419,466 |
  | `google/siglip-so400m-patch14-384`, public | `9fdffc58afc957d1a03a25b10dba0329ab15c2a3` | 9 | 3,515,156,215 |
  | `Zyphra/Zamba2-1.2B`, public | `6b05bf29d1bb4ca71a36d12f7da4d3120dcde7fe` | 8 | 4,862,106,692 |

  Together they are 100 files and 12,501,682,373 bytes. The largest file, `weights/vlm.pt`, has 3,992,656,443 bytes.
- The loader calls `from_pretrained` on both Base_Models and loads the Bundle's weights over them, so all three file sets are needed (read, S1 3.2.1 and S2 4.1).
- AWS documents 2 GB as the largest total size of the artifacts of one Greengrass component, and the limit cannot be raised (read, S1 3.5 gap 1).
- DDA holds no Hugging Face credential anywhere, and no DDA code can fetch files from a Hugging Face storage bucket (read, S1 3.7).
- In the JetPack 6 test the files were downloaded on a development machine and copied to the device. That route says nothing about production (S3 6.1 (5)).

#### Acceptance Criteria

1. THE Engine_Runtime SHALL load the Model from the three file sets, each at a recorded Model_Revision, and THE feature SHALL treat a file set at another revision as another version of the model. [Rests on: reading, S2 4.1; inference, from S3 2. State: candidate. No load completed on a device, so it waits for W1 and W4.]
2. THE Model_File_Set SHALL NOT travel as artifacts of a Greengrass component. [Rests on: reading and inference, S1 3.5 gap 1 and S2 8.2 (5); measurement of the sizes, S3 6.1 (5). State: confirmed in part on JP6: the sizes are measured. Whether Greengrass enforces the limit in DDA's flows was not checked (S1 7).]
3. THE Model_File_Set SHALL reach a device by a way that the design names, a download by the device or a container image, from a source that the owner has approved. [Rests on: reading, S1 3.5 gap 1 and S1 3.7. State: open, O3.]
4. WHERE the Base_Models are taken from their public repositories, THE transport SHALL send no credential for them. [Rests on: reading, S2 8.2 (5); measurement, S3 6.1 (5). State: confirmed in part by the JetPack 6 test: its download, which a development machine made, sent none.]
5. WHERE the source of the Bundle asks for a credential, THE credential SHALL be kept only where the owner has allowed it, and THE feature SHALL place no Hugging Face credential on a device unless the owner decides so. [Rests on: reading, S1 3.7 and 3.8 (upstream is gated) and S2 11.2, its decision D5. State: open, O3.]
6. WHEN a credential is sent to a source, THE transport SHALL send it to that source's own host only, and never to a host that a download is redirected to. [Rests on: reading, S1 3.7 and S2 4.2, where a download was redirected to another host. State: candidate.]
7. WHERE the source keeps no revisions, as a Hugging Face storage bucket keeps none, THE integrity of a file SHALL rest on the SHA-256 of Requirement 4 alone. [Rests on: reading, S1 3.7. State: candidate.]
8. THE Engine SHALL find the three file sets without a network request at run time. [Rests on: reading, S1 3.2.1 (`HF_HUB_OFFLINE=1` with a filled Hugging Face cache); inference, S2 4.2, that the cache's layout satisfies the loader. State: confirmed in part on JP6: the imports and the start of a load ran with no network. The load did not complete, so the layout is not shown (S3 3). It waits for W4, and JetPack 7 for W1.]
9. THE design SHALL state the disk that a device needs for the Model. The model files took 12.5 GB on the test device, beside the Engine_Environment of Requirements 6 and 7. [Rests on: measurement, S3 N9. State: confirmed on JP6 for the model files.]

### Requirement 4: Model Files: Verification and the Model Store

**User Story:** As a security reviewer, I want every file that the Engine loads checked before any load and unchangeable afterwards, so that nobody runs code on a station by changing a weight file.

**Targets:** JetPack 6 and JetPack 7. An answer of the Model's authors about weights in safetensors format could change this requirement (O14).

**Known so far.**

- The Engine loads `weights/vlm.pt` with `torch.load(..., weights_only=False)`, which unpickles the file and can run code from it. The heads, the projectors and the drafter are loaded with the default of `torch.load` (read, S1 3.2.2 and S2 4.3).
- Upstream's `MANIFEST.json` lists 13 files: six weight files and seven files of the OCR add-ons. It does not list the other ten files under `weights/`, among them three `projector.pt` files that the server loads (read, S2 4.3).
- On the test device all 100 files were checked before any load, with the files in the file cache: the Bundle's 83 files and its 13 manifest entries in 36 seconds, and the 17 files of the Base_Models in 10 seconds. From a cold cache it was not measured (measured, S3 N9).

#### Acceptance Criteria

1. THE Engine_Runtime SHALL use a file of the Model_File_Set only after it has found the file's size and SHA-256 equal to the values that are registered for the Model_Revision, and THE check SHALL cover every file of the three file sets, not only the entries of the Bundle's `MANIFEST.json`. [Rests on: reading, S2 4.3 and 8.2 (4), which corrects S1 3.5 gap 9. State: confirmed on JP6 as workable (S3 6.1 (4)).]
2. THE registered values SHALL be recorded with the model, apart from the files themselves, so that a changed copy cannot bring its own list. [Rests on: inference, from S2 4.3, where the files are compared with upstream's public listing and with values that were pinned beforehand. State: candidate.]
3. THE check SHALL be complete before the Engine is started, and so before any file is unpickled. [Rests on: reading, S1 3.5 gap 9 and S2 4.3. State: confirmed on JP6 as workable (S3 6.1 (4)).]
4. IF a file is missing, changed or extra, THEN THE Engine_Runtime SHALL fail the load with a reason that names the file, and SHALL NOT start the Engine. [Rests on: reading, S2 4.3. State: candidate.]
5. WHEN the files are verified, THE Model_Store SHALL be read-only for the Engine_Process. [Rests on: reading, S2 8.2 (4). State: confirmed in part on JP6: the imports, the GPU queries and the start of a load ran with the store mounted read-only, and nothing failed for a read-only file (S3 3 row 14). The load, the generation and the server wait for W4, and JetPack 7 for W1.]
6. THE design SHALL say when the check runs in relation to a load, with Requirement 19.5 in view: a check that reads the whole Model_File_Set right before a load lowers free memory. [Rests on: measurement, S3 6.1 (4) and S3 N1: the copy and the check of 12.5 GB left 588 MiB free; reading, S4 2.10 (5). State: candidate.]

### Requirement 5: Engine Environment on Both Targets

**User Story:** As a build engineer, I want the Engine to have a pinned Python environment of its own, so that its stack neither breaks the backend's nor depends on it.

**Targets:** JetPack 6 and JetPack 7.

**Known so far.**

- The Bundle pins `torch==2.10.0` and `transformers==5.5.4` and names `accelerate`, `safetensors`, `pillow`, `numpy`, `triton`, `mamba-ssm` and `causal-conv1d`. Its server needs `fastapi`, `uvicorn` and `scipy`. `triton` is the GPU kernel compiler of that name, not the inference server (read, S1 3.2.1 and S2 4.4).
- The backend pins `torch` 2.8.0 with `transformers<5` on JetPack 6, where vLLM fails every model load with `transformers` 5.x, and `torch` 2.9.0+cu130 on JetPack 7 (read, S1 3.1.4 and 3.6).
- The Bundle is not an installable package. It has no `pyproject.toml`, and its code is used through `PYTHONPATH` (read, S1 3.2.2).
- Triton compiles while the Engine runs. For each kernel it builds a small C module with `gcc` at first use and keeps it in its cache directory. The module includes `cuda.h` and `Python.h` and is linked against the driver's `libcuda.so.1` (read, S2 5.2).
- The Compose file mounts the host's `/usr/local/cuda` over the image's in the backend container (read, S2 5.1).

#### Acceptance Criteria

1. THE Engine SHALL run in a Python environment of its own, and THE feature SHALL NOT add, remove or change a package of the backend's environments for it. [Rests on: reading, S1 3.2.1 and 3.6 and S2 8.2 (1). State: confirmed in part on JP6 (S3 6.1 (1)): a second environment was built inside the backend's image from the image's own Python, and everything in it imports but `mamba_ssm`. Whether the Engine runs in it waits for W4, and JetPack 7 for W1.]
2. THE Engine_Environment SHALL ship inside each target's LocalServer image or as a unit of its own, as the owner decides (O7), and THE design SHALL state the growth of the image and of the build time that follows from each. [Rests on: reading, S1 5 (its options C and D) and S1 3.5 gap 2; measurement of the size on JP6, S3 N9. State: open, O7. The size on JetPack 7 waits for W1.]
3. THE Engine_Environment SHALL hold every package at an exact version. THE native packages SHALL be installed by hash from the index that is named for the target, before the others and without dependency resolution, because PyPI has a `torch` of the same version for aarch64 without CUDA, which pip prefers when it sees both indexes. THE design SHALL say whether the other packages are pinned by hash as well. [Rests on: reading, S2 5.2 for the hashes of the native wheels, the order and its reason, and the Steering (B), which fixes the version of every Python package that pip installs into the JetPack 6 backend image and names no hash of a package; inference, for an exact version where the Steering has no list, which is on JetPack 7 and in a unit of its own; measurement, S3 3 row 1. State: confirmed in part on JP6: the four native wheels were installed by hash from the Jetson_Index. The 50 wheels from PyPI came from a list without hashes, and the test kept pip's report, which has a SHA-256 for each of them. Whether they are pinned by hash is open, O4.]
4. THE Engine_Environment SHALL hold `sentencepiece` and `protobuf`, which the Bundle's `requirements.txt` does not name and which the tokenizer of the SigLIP Base_Model needs under `transformers` 5.5.4. [Rests on: reading, S2 5.2 and 8.2 (17). State: confirmed in part on JP6 (S3 6.1 (17)): both install and import. That the load needs them is not confirmed, because no load completed. It waits for W4, and JetPack 7 for W1.]
5. THE Engine_Environment SHALL hold no `kernels` package, because with it `transformers` takes the language model's kernels from the Hugging Face Hub and not from the installed packages. [Rests on: reading, S2 8.2 (18). State: confirmed on JP6 as built (S3 6.1 (18)).]
6. THE design SHALL record which form of the SigLIP image processor the Engine_Environment gives. Without `torchvision`, `transformers` takes the PIL form, which is what the JetPack 6 test built. Which form the Model's authors measured with is not known. [Rests on: reading, S2 5.2. State: candidate.]
7. THE Engine_Environment SHALL give Triton at run time a C compiler, the headers of the environment's Python, `cuda.h`, an assembler that knows the target's GPU, and a writable Kernel_Cache that lasts across starts of the Engine; or the image SHALL ship a filled Kernel_Cache. THE design SHALL say which of the two it takes. [Rests on: reading, S2 5.2 and 8.2 (12). State: confirmed in part on JP6 (S3 6.1 (12)): the compiler, the headers, `cuda.h` and the assembler are in place. Triton compiled nothing in the test, so whether it compiles with them waits for W4, and JetPack 7 for W1.]
8. THE Engine's `torch` SHALL find its CUDA libraries through directories that are registered with the dynamic loader in the image, or through an `LD_LIBRARY_PATH` that the Engine_Runtime sets for the Engine_Process. THE design SHALL say which, given that the llama.cpp runtime on `main` passes no `LD_LIBRARY_PATH` to its engine. [Rests on: reading and inference, S2 8.2 (16); measurement, S3 6.1 (16), which narrows it. State: confirmed in part on JP6: 15 of the 17 library names are in the loader's cache of the image, and the variable served the other two, the directory of cuDSS and the driver's `libcuda.so.1`. Whether the Engine runs with no variable once cuDSS is registered was not tried.]
9. IF the Engine runs inside the backend container, THEN nothing that the Engine needs SHALL sit under `/usr/local/cuda`. [Rests on: reading, S2 5.1 and 8.2 (15). The images already keep files outside that path for this reason: an assembler under `/opt/dda/cuda-bin` on JetPack 7, and the CUPTI library under `/opt/nvidia/cuda-extras/lib` on JetPack 6. State: confirmed on JP6 (S3 6.1 (15)): under that mount the libraries resolve and `torch` reports the GPU. Triton's compile under the mount was not tested (W4). JetPack 7 waits for W1.]
10. THE Engine_Environment SHALL hold no package of the OCR add-ons unless the owner decides that they are in scope. The server's five Tasks do not use them. [Rests on: reading, S2 4.4. State: open, O6.]
11. WHEN a step of the Engine's setup or build downloads, THE step SHALL verify the server's certificate, and certificate verification SHALL never be switched off. [Rests on: inference, S3 N6, which states the rule for what it measured in the JetPack 6 image. The rule is of no one target. State: candidate.]

### Requirement 6: Engine Environment on JetPack 6

**User Story:** As a build engineer, I want the JetPack 6 environment written down as the test found it, so that the image build starts from what is known to install and import on that target.

**Targets:** JetPack 6. Whether JetPack 6 stays a target is O9.

**Known so far** (measured, S3 3 rows 1 to 4, S3 N4 and S3 N9, unless marked).

- The environment was built in the JetPack 6 backend image from the image's Python 3.10.12, which has its `venv` module and its headers: four native wheels by hash from the Jetson_Index `jp6/cu126` (`torch` 2.10.0, `mamba_ssm` 2.2.6.post2, `causal_conv1d` 1.5.3 and `triton` 3.6.0; 1,005,193,461 bytes) and 50 wheels from PyPI. It took 91 seconds and is 2.7 GB. Without the two kernel packages it is 2.1 GB.
- `torch` 2.10.0, built for CUDA 12.6, reported the GPU (compute capability 8.7, bf16 support, 29.96 GiB) from a container that was not privileged, had no network and had no mount of the host's `/dev`. These were queries. No tensor was computed on the GPU.
- The image has gcc 11.4.0, `Python.h` of Python 3.10, and `cuda.h` and `ptxas` of CUDA 12.6. The `triton` 3.6.0 wheel brings neither `cuda.h` nor an assembler for this GPU.
- The model card names Python 3.12 and a "CUDA 12.8-capable driver", and the Model's authors report results on two workstation GPUs and on no Jetson. This environment is Python 3.10 with a `torch` that was built for CUDA 12.6. By S1, Python 3.12 is the version that the authors tested and not a need of the code: the pinned packages need Python 3.10 or newer (read, S1 3.2.1 and 3.6; inferred for what the card's Python version means).

#### Acceptance Criteria

1. THE JetPack 6 Engine_Environment SHALL be built for Python 3.10 with the native packages of the Jetson_Index `jp6/cu126`, or with builds that the design shows to be their equal. [Rests on: reading, S1 3.6 and S2 5.2; measurement, S3 3 row 1. State: confirmed in part on JP6: up to the imports and the GPU queries. Whether this environment loads the Model is not shown (S3 6.3) and waits for W4.]
2. THE JetPack 6 Engine_Environment SHALL bring `libcudss.so.0`, the one of the 17 shared library names of the pinned wheels that the image lacks. [Rests on: reading, S2 5.2 and 8.2 (14); measurement, S3 6.1 (14). State: confirmed on JP6: with NVIDIA's package `libcudss0-cuda-12` 0.8.0.10, `torch` imports and answers the GPU queries. No computation used the library.]
3. WHERE the JetPack 6 Engine_Environment holds `mamba_ssm`, it SHALL hold `setuptools` 61 or newer. [Rests on: measurement, S3 N5: `mamba_ssm` 2.2.6.post2 declares it, an environment of the image's Python brings 59.6.0, and `pip check` fails until a newer one is installed. State: confirmed on JP6.]
4. WHEN a step of the Engine's setup or build runs inside the JetPack 6 image and downloads, THE step SHALL meet Requirement 5.11 in one of two ways: the image gets a trust path for OpenSSL, or the step names the image's own certificate bundle. THE design SHALL say which. [Rests on: measurement, S3 N6: the image has no directory `/usr/lib/ssl`, so OpenSSL's defaults verify no server until `SSL_CERT_FILE` names the image's bundle; inference for the two ways, and for an image that is built from `main`. State: candidate. Whether pip alone would have passed, and whether anything of DDA itself is hit, was not checked.]
5. THE Engine SHALL take the driver's `libcuda.so.1` from the device, as the NVIDIA container runtime provides it, and SHALL NOT take the copy that the image holds in the `compat` folder of its CUDA toolkit. [Rests on: measurement of where the copies are, S3 N7; inference for the rule. State: candidate. Which copy the loader takes without the mount of the host's driver directory was not tried.]
6. THE JetPack 6 Engine_Environment SHALL link the `cuda.h` and the `ptxas` of CUDA 12.6 that the image holds into its Triton. [Rests on: reading, S2 5.2; measurement, S3 6.1 (12). State: confirmed in part on JP6: the links are in place. Whether Triton compiles with them waits for W4.]
7. THE design SHALL state the Decode_Tier of the Engine on JetPack 6. With either of the Jetson_Index's two pairs of `mamba_ssm` and `causal_conv1d`, and without them, the fast path of the language model is not assembled, and the Engine has its lowest tier. IF the owner asks for the full tier, THEN THE image build SHALL bring a `mamba_ssm` that imports beside `transformers` 5.5.4 and is built against `torch` 2.10.0 for this target. [Rests on: measurement, S3 3 row 3 and S3 N4: with `mamba_ssm` 2.2.6.post2 and `causal_conv1d` 1.5.3 the extension modules load and `import mamba_ssm` fails on two names that `transformers` 5.5.4 does not have, and with 2.2.5 and 1.5.2 the extension modules fail on an undefined symbol; inference for what a build would need, which was not tried. Which `mamba_ssm` the Model's authors run with is not known. State: open, O11. The tier in a process that generated waits for W4. An answer of the Model's authors could change this criterion (O14).]
8. THE design SHALL say whether the JetPack 6 Engine_Environment holds the two kernel packages at all. As wheels they are 371 MB and 103 MB, and with the pins of today they give no faster tier. [Rests on: measurement, S3 N4. State: open, O11.]

### Requirement 7: Engine Environment on JetPack 7

**User Story:** As a build engineer, I want what was read about the JetPack 7 environment kept apart from what is measured, so that the JetPack 7 test can fill in each point.

**Targets:** JetPack 7. Every criterion waits for the Bundle_Validation on JetPack 7 (W1). An answer of the Model's authors about a Jetson could change this requirement (O14).

**Known so far** (read, S2 5.2 unless marked; nothing is measured).

- The JetPack 7 image starts from a CUDA 13.0 image on Ubuntu 24.04. The backend's Python is 3.11, with `torch` 2.9.0+cu130.
- The Jetson_Index has the four native packages for JetPack 7 under `sbsa/cu130`, for Python 3.12 (1,094,533,343 bytes) and for no other Python version. Python 3.11 would mean building them from source (read, S2 8.1).
- The model card names CUDA 12.8. The Model's authors have not tested CUDA 13.0 (read, S1 3.6).

#### Acceptance Criteria

1. THE JetPack 7 Engine_Environment SHALL be built for Python 3.12, with the `venv` module and the headers of that Python, which the image installs for its Python 3.11 only. [Rests on: reading, S2 5.2; inference that both must be added. State: candidate, W1.]
2. WHERE the JetPack 7 Engine_Environment takes the Jetson_Index's `torch` 2.10.0, it SHALL bring `libcudss.so.0` for CUDA 13 and the NVPL libraries `libnvpl_blas_lp64_gomp.so.0` and `libnvpl_lapack_lp64_gomp.so.0`, which no file of `main` under `src` or `station_install` names, and THE design SHALL record which other of the wheels' 18 shared library names the image lacks. [Rests on: reading, S2 5.2 and 8.2 (14). State: candidate, W1. What the image holds is not known.]
3. THE JetPack 7 Engine_Environment SHALL name, in `TRITON_PTXAS_BLACKWELL_PATH`, an assembler that knows `sm_110`. `triton` 3.6.0 reads that variable for a Thor. The image's `TRITON_PTXAS_PATH` covers its own `triton` 3.5 only, and the assembler inside the `triton` 3.6.0 wheel does not know `sm_110`. [Rests on: reading, S2 5.2 and 8.2 (13). State: candidate, W1. That `triton` 3.6.0 then works with the image's assembler of CUDA 13.0 is inferred.]
4. THE design SHALL choose between two builds of `torch` 2.10.0 for JetPack 7, and SHALL record the choice: the Jetson_Index's, which the kernel packages were built beside and which needs cuDSS and NVPL from NVIDIA's package index; or the one of PyTorch's own index, which brings its CUDA libraries inside the environment and names neither cuDSS nor NVPL, and against which the Jetson_Index's kernel packages are not known to load. [Rests on: reading, S2 5.2 and the closing paragraph of S2 8.2. State: open, W1, which runs the Jetson_Index's build only.]
5. WHERE the Engine runs inside the JetPack 7 backend container, THE Engine_Environment SHALL take neither its assembler nor `cuda.h` nor a library from `/usr/local/cuda`, because there the host's directory covers the image's CUDA toolkit. [Rests on: reading, S2 5.1 and 8.2 (15). State: candidate, W1.]
6. THE JetPack 7 Bundle_Validation SHALL record whether the JetPack 7 image has the trust path that the JetPack 6 image lacks (Requirement 6.4), whether `mamba_ssm` imports there, and which Decode_Tier the Engine reaches. [Rests on: inference, S3 7 (6) and (7), from what S3 N4 and N6 measured on JetPack 6. State: open, W1.]

### Requirement 8: Engine Process

**User Story:** As a device operator, I want the Engine to run as a confined process of its own that only the LocalServer starts, stops and talks to, so that a fault in the Model's code cannot take the backend or the vision models down.

**Targets:** JetPack 6 and JetPack 7.

**Known so far.**

- The server is started as `python serve/engine_shim.py --model-dir <bundle> --port <port>`. In the code the defaults are port 9150, where the model card says 8150, host `0.0.0.0` and device `cuda`. The server has no authentication and no option for a key (read, S1 3.2.2 and 7, S2 9.3).
- The server refuses to start without the multi-token prediction heads, serves one request at a time under one lock, and is CUDA-only as shipped (read for the code, inferred for the last; S1 3.2.2).
- The server keeps state: a scene cache, a rolling window for each camera, background references in a file beside its script, and thresholds from a calibration file. Further settings are environment variables of the server process (read, S1 3.2.2 and 3.2.3).
- The model card recommends `CUBLAS_WORKSPACE_CONFIG=:4096:8` and a `TRITON_CACHE_DIR` that lasts across starts (read, S1 3.2.2). Both are variables of the server process, so they are candidates for the list of criterion 3. By its name the second is the directory of the Kernel_Cache of Requirement 5.7 (inferred). No source says what the first is for, so whether it bears on Requirement 14.6 is for the design to find out.
- The backend process must not initialize CUDA (read, S1 3.5 gap 3).
- The backend container runs privileged, with the host's network and with the host's `/dev` among its mounts (measured, S3 N8). For the device test, the owner's consent to running the Model's code did not cover a privileged container with the host's `/dev` (read, S2 7.3).
- On `main` the llama.cpp runtime runs one engine process for each loaded model on a loopback port, as a user of its own, with a fixed list of environment variables and a key that the manager makes anew at each start (read, S1 3.1.5 and 3.5 gap 9, S2 9.1).

#### Acceptance Criteria

1. THE Engine SHALL run as a process of its own, apart from the backend process, and THE backend process SHALL NOT initialize CUDA on its behalf. [Rests on: reading, S1 3.5 gap 3 and S2 8.2 (1). State: candidate.]
2. THE Engine_Runtime SHALL start the Engine with a loopback address and a port that it names itself, and THE Engine SHALL listen on `127.0.0.1` only and open no second listener. [Rests on: reading, S1 3.2.2 and S2 8.2 (2). State: candidate. No server was started in the JetPack 6 test, so that the server honours the address is not observed (S3 6.1 (2)). It waits for W1 and W4.]
3. THE Engine_Process SHALL get a fixed list of environment variables that the design writes down, and no other variable of the backend. [Rests on: reading, S1 3.5 gap 9 and S2 8.1 row 14. State: confirmed in part on JP6 (S3 3 row 14): the imports, the GPU queries and the start of a load ran with a fixed list, and nothing failed for a missing variable. Whether the load, the generation and the server run so waits for W4, and JetPack 7 for W1.]
4. THE Engine SHALL need neither the rights of a privileged container nor the host's network nor the host's `/dev` to reach the GPU, and THE design SHALL say which of the three the Engine_Process is denied. WHERE the design runs it inside the backend container, which has all three, THE design SHALL say which of them the process keeps and why. [Rests on: measurement, S3 N8 and S3 3 row 2; reading, S4 2.5, which settles that the rights of a container play no part in the Standstill. State: confirmed in part on JP6: for queries about the GPU. For a loaded Model it waits for W4, and JetPack 7 for W1. Which of the three the process keeps waits for O7.]
5. THE Engine_Process SHALL run as a user of its own that owns nothing but the Engine's state and cache directories. [Rests on: reading, S1 3.5 gap 9, for a user of its own; inference for what that user owns. State: open, W1 and W4. Whether such a user reaches the GPU on a Jetson, and with which group, was to be measured and was not reached (S3 3 row 15).]
6. THE Engine SHALL need no network at run time, and THE design SHALL say whether the Engine_Process is also denied one. [Rests on: reading, S2 8.1 row 14. State: confirmed in part on JP6 (S3 3 row 14), as far as criterion 3 is. The rest waits for W4, and JetPack 7 for W1.]
7. THE Engine_Runtime SHALL send the Engine one request at a time, and SHALL itself queue or refuse the requests that arrive meanwhile. THE design SHALL say which of the two it does. [Rests on: reading, S1 3.2.2 and S2 8.2 (6). State: candidate. How two callers behave was not measured (S3 6.1 (6)) and waits for W1 and W4.]
8. THE Engine SHALL write only into directories that the Engine_Runtime gives it for its state and its Kernel_Cache, and never into the Model_Store. [Rests on: reading, S1 3.2.2 and S2 8.2 (19). State: confirmed in part on JP6: up to the start of a load, with every other directory read-only. The rest waits for W4, and JetPack 7 for W1.]
9. WHERE an image holds vLLM, as the JetPack 6 and the JetPack 7 image do, THE LocalServer SHALL start the Engine_Runtime beside the vLLM runtime, and THE design SHALL say how the Text_Generation_API and the status surfaces tell the models of the two engines apart. On `main` an image starts the vLLM runtime or the llama.cpp runtime, and never both. [Rests on: reading, S1 3.1.5; inference. State: candidate.]

### Requirement 9: Engine Lifecycle

**User Story:** As a device operator, I want the Model to load, report its state, stop and come back after a restart as DDA's other models do, so that the status surfaces that I know keep telling the truth.

**Targets:** JetPack 6 and JetPack 7.

**Known so far.**

- The server loads, warms up and only then listens. Its own warm-up request carries a flat gray picture, which its fail-closed check refuses, so it generates nothing, and the first real request after a start pays the one-time costs (read for the warm-up, S2 1 and 8.2 (10); inferred for where the cost falls, S2 12).
- For a llama.cpp engine on `main` the start limit is 900 seconds and the stop grace is 20 seconds (read, S2 8.1 rows 6 and 16).
- On JetPack 6 the test's process, caught in the Standstill, did not end on SIGKILL. All of its 83 threads but one ended, and the process stayed as a zombie until the reboot (measured, S3 N3). That `docker rm -f` of a container which holds such a process does not come back either is inferred and was not tried (S3 N3). It bears on criterion 5 if the Engine gets a container of its own (O7).
- After the unclean restart DDA came back by itself. The device's services and the LocalServer's containers start with the device, the containers were healthy 13 seconds after they started, and the three vision models read `READY` 157 seconds after the device answered again (measured, S3 N3 and N10).

#### Acceptance Criteria

1. THE Engine_Runtime SHALL report the Model with the Model_States and on the status surfaces that the LocalServer uses for its other text-generation models. A Model_State beyond these SHALL be added only where criterion 5 asks for one. [Rests on: reading, S1 3.5 gap 3 and S1 5: the lifecycle, status and API surfaces that exist are reused; inference for the second sentence, from criterion 5. State: candidate.]
2. IF the verification, the memory check or the start of the Engine fails, THEN THE Engine_Runtime SHALL set the Model to `FAILED` with a reason that names the step, and SHALL leave every other model and the vision stack as they were. [Rests on: inference, from S1 3.5 gap 3 and S2 8.1 row 17. State: candidate.]
3. THE Engine_Runtime SHALL NOT take a started server for a warm one. THE design SHALL state the rule under which the Model reads `READY`: after a warm-up request with a real picture, or with a first request that is allowed its one-time cost. [Rests on: reading, S2 8.2 (10) and 8.1 row 8. State: open, W1 and W4: what a first request costs is not measured.]
4. THE design SHALL set the Engine's start time limit, the health gate and the time limits of the Model_Component's lifecycle from start times that are measured with an empty and with a filled Kernel_Cache. [Rests on: reading, S2 8.1 row 6. State: open, W1 and W4: no server was started on either target.]
5. WHEN an unload is requested or the backend shuts down, THE Engine_Runtime SHALL signal the Engine_Process to stop, wait for a bounded time, and then kill it. IF the process is still there when the wait after the kill ends, THEN THE Engine_Runtime SHALL report that the process cannot be ended, as a Model_State of its own or as the reason of `FAILED`, SHALL NOT report success, and SHALL NOT wait without a limit. THE design SHALL say which of the two it reports. [Rests on: measurement, S3 N3; reading, S4 2.3 and 2.10 (7), which confirms it. State: candidate. The need is measured on JP6, and a manager's behaviour was not tried. The length of the wait waits for a measured stop (W1 and W4).]
6. THE design SHALL say whether a load right after an unload is safe. On JetPack 6 it is not safe for vLLM. [Rests on: reading, S2 8.1 row 16. State: open, W1 and W4.]
7. WHEN the backend restarts or the device starts again, THE Engine_Runtime SHALL bring a Model that was loaded back to `READY` without a manual step. [Rests on: reading, S1 3.5 gap 3 (recovery after a restart); measurement, S3 N10, for DDA itself. State: candidate.]
8. IF the Engine refuses to start because the multi-token prediction heads are missing, THEN THE Engine_Runtime SHALL report that as the reason of the failed load. [Rests on: reading, S1 3.2.2. State: candidate.]

### Requirement 10: Memory Check Before a Load

**User Story:** As a device operator, I want a Model that does not fit refused before it starts, with the figures that explain why, so that it takes no memory from the models that are running.

**Targets:** JetPack 6 and JetPack 7. Criterion 3 is of JetPack 6 only.

**Known so far.**

- The model card names a GPU with 8 GB or more and a peak of about 6.4 GB with all heads loaded. It gives no figure for host memory at a load (read, S1 3.2.1). On a Jetson the memory is unified and is shared with the vision models and with vLLM (read, S1 3.5 gap 3).
- On the JetPack 6 device, with DDA's three vision models loaded, 21,847,284 kB of 31,420,532 kB were available before the test. In the eight seconds of the one load attempt, available memory fell from 21,869 MiB to 20,029 MiB, and the process held 4,898,740 kB resident when it stood still (measured, S3 3 rows 2 and 7). No figure exists for a loaded Model on either target.
- DDA's memory checks before a load of a vLLM model or a llama.cpp model read `MemAvailable` (read, S4 2.6).

#### Acceptance Criteria

1. THE Engine_Runtime SHALL check memory before it starts the Engine, and IF the Model does not fit, THEN it SHALL fail the load with a reason that states the figures that it compared. [Rests on: reading, S1 3.5 gap 3 and S2 8.1 row 7. State: open, W1 and W4: the Model's memory at the peak and at rest is not measured.]
2. THE Portal's fit check for the Model and the device's check SHALL use the same measured figures. [Rests on: reading, S2 8.1 row 7. State: open, W1 and W4.]
3. WHERE the target is the JP6_Target, THE check SHALL meet Requirement 19.5. [Rests on: measurement, S3 N1; reading, S4 2.10 (5). State: candidate.]
4. THE design SHALL state what DDA promises for the vision models while the Model is loaded. [Rests on: reading, S2 8.1 row 17. State: open, W1 and W4. The JetPack 6 test says nothing about either side's times while DDA infers: by its reads, the vision models did no work during it (S3 3 row 17).]

### Requirement 11: Health and Liveness

**User Story:** As a device operator, I want DDA to tell a busy Engine from a dead one, so that a long request does not get the Engine restarted and a dead Engine does not read `READY`.

**Targets:** JetPack 6 and JetPack 7. Criterion 3 is of JetPack 6 only.

**Known so far.**

- The Engine's `/health` route is not expected to answer while a request runs, because the Chat_Route calls the engine inside the server's event loop (read for the code, inferred for the effect; S2 8.2 (11)).
- The server reports errors inside an HTTP 200 (read, S2 8.1 row 13).
- On JetPack 6, DDA's own health route answered 200 in all 20,007 samples, and its three models read `READY` at every read, during the 5 hours 34 minutes of the Standstill (measured, S3 N2). Requirement 19 has what follows from that.

#### Acceptance Criteria

1. THE Engine_Runtime SHALL judge whether the Engine is alive by the Engine_Process, or SHALL allow for the length of a request, and SHALL NOT take a `/health` that is silent while a request runs for a dead Engine. THE design SHALL say which of the two it does. [Rests on: reading and inference, S2 8.2 (11). State: candidate. How long `/health` takes while a request runs was not measured (S3 6.1 (11)) and waits for W1 and W4.]
2. IF the Engine_Process exits while the Model is `READY`, THEN THE Engine_Runtime SHALL set the Model to `FAILED` within a bounded time, with what the process left as the reason. [Rests on: inference, from S2 8.1 row 13: how DDA tells a busy engine from a dead one. State: candidate.]
3. WHERE the target is the JP6_Target, THE health of the Model SHALL meet Requirements 19.6 and 19.11. [Rests on: measurement, S3 N2; reading, S4 2.10 (6). State: candidate.]

### Requirement 12: Request and Answer Adapter

**User Story:** As a workflow author, I want DDA to speak the Model's own request and answer forms, so that its answers arrive as DDA results and no caller reaches the server's privileged prompts.

**Targets:** JetPack 6 and JetPack 7.

**Known so far** (read, S1 3.2.3 and 3.4.1, S2 8.2 and 9.3; no request was sent in any test).

- The Engine has three routes: `GET /health`, `GET /v1/models` and the Chat_Route. A request is an OpenAI chat body with one user message that holds a text part and one image part as a `data:` URL. The server keeps one image for each request, and the Model raises unless there is exactly one. The model card's client resizes the picture to 384 pixels on its longest side and sends it as JPEG of quality 90. The server decodes greedily and ignores `temperature`.
- A tag at the start of the text chooses the Task. The answer is in `choices[0].message.content`. The fields are those that the server's code writes:

  | Task | Prompt | Answer |
  | --- | --- | --- |
  | `detect` | `[detect]` alone. The engine uses its own fixed question. | JSON: `mode`, `answer`, `answer_generated`, `p_yes`, `threshold`, `evidence`, `window`, `gate`, `gate_mode`, `cam`, `raw`, `contract`, `spec`, and `error` when the answer could not be parsed |
  | `seg` | `[seg] Segment the defect.` | JSON: `mode`, `head`, `profile`, `target`, `instance_count`, `instances[]` (`bbox`, `centroid_norm`, `peak_prob`, `severity`, `area_frac`, and optionally `label`, `label_p`, `mask_rle`), `bbox`, `threshold`, `mask_area_frac`, `peak_prob`, `mask_rle`, `object_bbox`, `object_mask_rle`, `summary`; or `instances: []` with `gated` |
  | `od` | `[od] Localize the defect.` | JSON: `mode`, `bbox`, `object_bbox`, `source`, `target`, `instance_count`, `instances[]` without masks; or `gated` |
  | `anomaly` | `[anomaly] Localize the defect.` | JSON: `mode`, `head`, `anomaly_score`, `mean_prob`, `threshold`, `instance_count`, `instances[]`, `mask_area_frac`, `mask_rle`, and optionally `summary` and `bbox`. The map itself is not returned. |
  | `caption` | `[caption] Describe this <noun> in one short sentence, noting any visible damage or defects.` | Plain text, of at most 64 tokens by the server's default |

- Boxes are normalized `[x0, y0, x1, y1]`. Masks are run-length encoded as `{"size": [h, w], "counts": [...]}`, row-major, starting with a run of zeros. A blank, black or blown-out frame is answered with `{"mode": "error", "error": "fail-closed: …"}`, in an HTTP 200.
- Further tags come first in the prompt: an object profile, the gate, a camera id, a target type, sliders, and `[fresh]`. The Chat_Route also answers `[stats]` with its last requests and log lines, takes `[bg]` to write a reference file beside its script, and has two debug prompts.
- Without a cache tag the server can return, for a picture that hashes like the one before it, the answer that it generated for that one, up to five times.
- With the server's defaults a `seg`, `od` or `anomaly` answer follows the Verdict: a "no" gives `instances: []` with a `gated` text, and no mask, box or score. A second `gated` text says that the head found nothing.
- The vLLM path of the LLM_Inference_Node wraps a prompt in a chat template, appends DDA's own JSON instruction in anomaly mode and expects `is_anomalous` and `confidence` in the answer, can attach a reference image, and sends a temperature of 0.7 by default. The Model takes none of these.

#### Acceptance Criteria

1. THE Adapter SHALL send the prompt bare: the Task's tag and the allowed tags first, then the Task's text, with no role wrapper, no chat template and no instruction that DDA appends. [Rests on: reading, S1 3.2.3 and 3.4.1 and S2 8.2 (7). State: candidate (S3 6.1 (7): not tested).]
2. THE Adapter SHALL send exactly one picture with each request, and THE design SHALL state how DDA sizes and encodes it. [Rests on: reading, S1 3.2.3. State: candidate.]
3. THE Adapter SHALL build the prompt itself from a list of allowed Tasks and tags, and SHALL NOT pass a caller's text through as the prompt. A value that a caller supplies, such as the noun of `caption`, an object profile or a camera id, SHALL be checked against the form that the design allows before it enters the prompt, so that no caller reaches `[stats]`, `[bg]`, a debug prompt or a tag that is not on the list. IF a request names a Task, a tag or a value that is not allowed, THEN THE Adapter SHALL refuse it with a reason and SHALL send nothing to the Engine. [Rests on: reading, S2 9.3 (4); inference for the supplied values and for the refusal. State: candidate.]
4. THE Adapter SHALL send a cache tag with every request, so that no answer is served from the server's cache for another picture. [Rests on: reading, S2 8.2 (9). State: open, W1 and W4, which say which tag, `[fresh]` or `[nocache]`, and what each costs (S2 8.1 row 11).]
5. THE Adapter SHALL read the answer from `choices[0].message.content`: as JSON for `detect`, `seg`, `od` and `anomaly`, and as text for `caption`. [Rests on: reading, S1 3.2.3 and S2 8.2 (7). State: candidate. What real answers contain waits for W1 and W4.]
6. IF an answer in an HTTP 200 carries an `error` field or the mode `error`, THEN THE Adapter SHALL treat the request as failed and SHALL keep the server's text as the reason. [Rests on: reading, S1 3.2.3 and S2 8.2 (7). State: candidate.]
7. WHEN a `seg`, `od` or `anomaly` answer is empty on purpose, with `instances: []` and either of the two `gated` texts, THE Adapter SHALL treat it as a result and not as an error, and SHALL keep which of the two texts it was. [Rests on: reading, S2 8.2 (8). State: candidate (S3 6.1 (8): not tested).]
8. THE Adapter SHALL map the `answer` and the `p_yes` of `detect` to DDA's `is_anomalous` and `confidence`, and THE design SHALL state the map, the case of `answer: null` included. [Rests on: reading, S1 3.4.1 and S1 5. State: open, W1 and W4 (S2 8.1 row 9).]
9. THE Adapter SHALL convert the Model's boxes and masks to the coordinates of the source frame. [Rests on: reading, S1 3.2.3 and S1 3.5 gap 6. State: candidate. Whether the encoding of the instance masks that `main` has for RF-DETR-Seg equals the Model's was not checked (S1 3.5 gap 6).]
10. THE Adapter SHALL NOT send the Engine a reference image or a system prompt, and THE feature SHALL NOT present a temperature or a `top_p` as a setting of this Model, because its server decodes greedily and ignores them. THE design SHALL state what the Text_Generation_API answers to a request that carries one of the four for this Model, and THE documentation SHALL say it. [Rests on: reading, S1 3.4.1. State: candidate.]
11. THE design SHALL state how a request's `max_tokens` relates to the server's own cap for `caption`. [Rests on: reading, S1 3.2.3. State: candidate.]
12. WHERE a workflow wants several Tasks for one picture, THE design SHALL state whether DDA sends them one after another, and in which order. [Rests on: reading, S2 8.1 row 8. State: open, W1 and W4, which say what `od` and `anomaly` cost after `seg` on the same picture.]
13. THE design SHALL state what the streaming route of the Text_Generation_API does for this Model, whose server returns a whole answer as one chunk. [Rests on: reading, S1 3.2.3, and B for the route. State: candidate.]
14. THE design SHALL state how a request to the Text_Generation_API names the Task and the settings of Requirement 14 for this Model, and what the API answers to a `prompt` that it does not take. [Rests on: reading, B for the route, whose request carries a free `prompt` (`src/backend/endpoints/text_generation.py`); inference, from criterion 3, which lets no caller's text through as the prompt. State: candidate.]

### Requirement 13: Workflow Node and Catalog

**User Story:** As a workflow author, I want to choose the Model and one of its Tasks in a workflow node, so that its Verdict drives filters, conditions and outputs as today's VLM node does.

**Targets:** JetPack 6 and JetPack 7.

**Known so far** (read, S1 3.1.3 and 3.5 gap 5, and B for the state of `main`).

- The LLM_Inference_Node has the parameters `modelName`, `prompt_template`, `anomaly_mode`, `max_tokens`, `temperature`, `top_p`, `system_prompt` and `max_image_dimension`, a second input for a reference image, and mappings for the vLLM architectures only. The validator requires a `vllm` record for it.
- After the pipeline run the node's processor posts to `http://localhost:5000/text-generation/{model}/generate`. Freeform mode stores the text. Anomaly mode stores `is_anomalous` and `confidence` flat in the run metadata, where filters, conditions and outputs read them.
- The node's client waits 130 seconds, and the API 120 seconds (read, S2 8.1 row 8).
- The catalog exists twice, in the Portal's layer and as a vendored copy on the device, and baseline tests pin it. The later stages of the llama.cpp engine work, which are not on `main`, plan changes to the same catalog files and Portal files.

#### Acceptance Criteria

1. THE workflow catalog SHALL offer a node with which a workflow runs a chosen Task of the Model on a frame, and THE design SHALL decide whether that node is the LLM_Inference_Node with more parameters or a node type of its own. [Rests on: reading, S1 3.5 gap 5. State: candidate.]
2. THE node SHALL offer the Task and the settings of Requirement 14 as parameters whose values the Adapter can check (Requirement 12.3), and SHALL offer no prompt text that reaches the Engine unchecked. [Rests on: reading, S1 3.5 gaps 5 and 8 and S2 9.3 (4). State: candidate.]
3. THE node SHALL compile for `arm64_jp6` and `arm64_jp7` only, and THE validator SHALL require a record of the Model's kind for it. [Rests on: decision D1; reading, S1 3.5 gap 5. State: decided for the targets, candidate for the validator.]
4. WHEN the node runs `detect`, THE run metadata SHALL carry `is_anomalous` and `confidence` where today's anomaly mode puts them, so that existing filters, conditions and outputs need no change. [Rests on: reading, S1 3.1.3 and S1 5. State: candidate.]
5. WHEN the node runs `caption`, THE run SHALL store the text where today's freeform mode stores it. [Rests on: reading, S1 3.5 gap 6 and S1 5. State: candidate.]
6. THE node SHALL NOT take a reference image for the Model. [Rests on: reading, S1 3.4.1. State: candidate.]
7. THE node's call SHALL reach the Engine on a device with either form of Sign_In on (Requirement 18.5). [Rests on: reading, S2 9.2 and 9.3 (3). State: candidate.]
8. THE design SHALL set the time limits of the node and of the Text_Generation_API for this Model from measured times of the Tasks. [Rests on: reading, S2 8.1 row 8. State: open, W1 and W4.]
9. THE two copies of the catalog SHALL change together, with the baselines that pin them, and THE design SHALL fit its changes to the llama.cpp engine work that plans to change the same files. [Rests on: reading, S1 3.5 gaps 5 and 7. State: candidate.]

### Requirement 14: Per-Line Settings and Calibration

**User Story:** As a quality engineer, I want to set the Model for my line and my camera, so that a Verdict rests on thresholds that fit my parts.

**Targets:** JetPack 6 and JetPack 7.

**Known so far** (read, S1 3.2.2 and 3.2.3 and S2 8.2 (19)).

- By the model card the Verdict "is not calibrated for new lines out of the box". Calibration is for each camera, from about 20 clean and 20 defective frames, and no calibration file ships. The server reads the thresholds from the file that `RAINIER_DETECT_CALIB` names.
- A `[bg]` request writes background references into a file beside the server's script, and no variable names that path.
- The server keeps a rolling window for each camera for its confidence gate, and a scene cache. By the card, a small new defect on a static view "can be served the previous clean result for up to five requests" unless the request carries `[fresh]`.
- The object profiles that ship are `generic`, `shoes`, `packaging`, `pcb`, `electronics`, `clothing`, `metal`, `weld` and `painted_frame`.

#### Acceptance Criteria

1. THE feature SHALL let a workflow set, for each node, the object profile and the camera id, and those of the gate and slider tags that the design admits. [Rests on: reading, S1 3.5 gap 8. State: candidate.]
2. THE design SHALL give each camera an id of its own, so that the gate's window of one camera holds no frames of another. [Rests on: inference, from S1 3.2.2. State: candidate.]
3. THE feature SHALL treat a calibration for each camera as required before a Verdict is used, or as an option, as the owner decides (O15), and THE documentation SHALL say that the Verdict is not calibrated for a new line out of the box. [Rests on: reading, S1 3.2.3 and S2 8.1 row 10. State: open, O15, after the first look at Verdicts on defective and on clean pictures that W1 and W4 give.]
4. WHERE calibration is supported, THE calibration file SHALL lie outside the Model_Store and be named to the Engine through `RAINIER_DETECT_CALIB`, and THE design SHALL say how the file is made, kept across restarts and deployments, and removed. [Rests on: reading, S2 8.2 (19) and S1 3.5 gap 8. State: candidate.]
5. THE design SHALL decide whether background references are supported. With a read-only Model_Store the Engine cannot keep them as shipped. IF they are supported, THEN THE design SHALL say how their file gets a writable place (Requirement 1.8). [Rests on: reading, S2 8.2 (19). State: candidate (S3 6.1 (19): not tested).]
6. THE design SHALL state which settings make the Model's answers the same from run to run and across restarts. [Rests on: reading, S2 8.1 row 12. State: open, W1 and W4.]

### Requirement 15: Results for the Operator

**User Story:** As an operator, I want to see the Model's verdict, caption, masks, boxes and anomaly score on the frame that was inspected, so that I can act on what the Model found.

**Targets:** JetPack 6 and JetPack 7.

**Known so far** (read, S1 3.1.3, 3.1.5 and 3.5 gap 6).

- Today the device's web UI shows a VLM node's text, a verdict badge and the frames, and the HMI shows `is_anomalous`, `confidence` and the text.
- Mask and box overlays in the run results come from the artifacts that the embedded Triton pipeline writes. Of the nodes that call a model, the Bedrock node alone can draw boxes from an answer. On `main`, instance masks of RF-DETR-Seg models reach the run preview.

#### Acceptance Criteria

1. THE Verdict and the caption SHALL appear in the run results of the device's web UI and in the HMI, where the results of today's VLM node appear. [Rests on: reading, S1 3.5 gap 6. State: candidate.]
2. THE masks of `seg`, the boxes of `od`, and the mask and the `anomaly_score` of `anomaly` SHALL reach the operator in the run results of the device's web UI and in the HMI, drawn on the inspected frame. [Rests on: decision D2; reading, S1 3.5 gap 6 and S2 8.2 (21): these need new result paths. State: decided as scope, candidate for the paths (S3 6.1 (21): not a matter of the test).]
3. THE results SHALL be available to the workflow's outputs, filters and conditions. [Rests on: reading, S1 5: masks, boxes and the anomaly score in run results, outputs and the HMI. State: candidate.]
4. WHEN an answer is empty on purpose (Requirement 12.7), THE result views SHALL show it as a result that differs from an error and from a missing answer, and THE design SHALL state what DDA shows for a frame whose Verdict is "no". [Rests on: reading, S2 8.2 (8) and 8.1 row 9. State: open, W1 and W4.]
5. WHEN a request failed (Requirement 12.6), THE run SHALL show the failure with the server's reason. [Rests on: inference, from S1 3.2.3. State: candidate.]
6. THE design SHALL say whether it reuses a result path that `main` has, the instance masks of RF-DETR-Seg or the boxes of the Bedrock node, or builds its own. [Rests on: reading and inference, S1 3.5 gap 6. State: candidate.]

### Requirement 16: Portal: Model Kind, Packaging, Publishing and Deployment

**User Story:** As a portal user, I want to register the Model, publish it and deploy it to the devices that can run it, so that no station needs a hand-made setup.

**Targets:** JetPack 6 and JetPack 7. That the Portal's side belongs to the scope is D2 as it was read (O2).

**Known so far** (read, S1 3.1.2, 3.1.3 and 3.5 gap 7).

- The Portal registers a vLLM model from a Hugging Face model ID or from an archive in S3, with a closed set of engine settings. It runs a fit check, packages two files, and publishes a component that depends on the target's LocalServer and that stages and loads the model in its Startup.
- The later stages of the llama.cpp engine work plan registration, packaging and deployment for a second engine in the same Portal files, and are not on `main`.
- The component of a vision model sends its load request to the device API without a credential, so on a device with Sign_In on the model does not load by itself (S1 3.5, from the records of an earlier task; `docs/multi-runtime-inference.md` on `main` describes it, B).

#### Acceptance Criteria

1. THE Portal SHALL know the Model as a kind of model of its own, with `arm64_jp6` and `arm64_jp7` as its only targets. [Rests on: decisions D1 and D2; reading, S1 3.5 gap 7 and S2 8.2 (20). State: decided for the targets, candidate for the rest (S3 6.1 (20): not a matter of the test).]
2. WHEN a Model is registered, THE Portal SHALL record the Model_Revision of each of the three file sets, the size and the SHA-256 of every file (Requirement 4.2), and the source (Requirement 3.3). [Rests on: inference, from S1 3.5 gaps 1 and 7 and S2 4.3. State: open, O3.]
3. THE Model_Component SHALL carry no file of the Model_File_Set as an artifact, SHALL depend on the LocalServer of its target, and SHALL stage the Model and ask for its load in its lifecycle. [Rests on: reading, S1 3.5 gap 1 and S1 3.1.3. State: candidate.]
4. THE load that the Model_Component asks for SHALL reach the Engine_Runtime on a device with either form of Sign_In on. [Rests on: reading, `docs/multi-runtime-inference.md` on `main` (B) for the limit that S1 3.5 names, and S2 9.3 (3). State: candidate.]
5. THE Portal SHALL run a fit check for the Model against the device's memory (Requirement 10.2). [Rests on: reading, S1 3.5 gap 7 and S2 8.1 row 7. State: open, W1 and W4.]
6. THE Portal SHALL refuse, in its backend and in its frontend alike, to deploy the Model_Component to a device whose recorded Target_Architecture is not a target with a go from a Bundle_Validation (Requirement 2.1), or whose LocalServer does not carry the Engine_Runtime. [Rests on: reading, S1 3.5 gap 7 (the deployment gate); inference for the LocalServer's version. State: candidate.]
7. THE Portal's frontend SHALL offer registration, the model's detail with its fit findings, publishing and deployment for the Model, and SHALL label it apart from vLLM models. [Rests on: reading, S1 3.5 gap 7. State: candidate.]
8. THE design SHALL fit its Portal changes to the llama.cpp engine work that plans to change the same files. [Rests on: reading, S1 3.5 gap 7. State: candidate.]

### Requirement 17: Security of the Model's Code and Weights

**User Story:** As the owner, I want the Model's code and weights to run on a station only as verified, confined and approved, so that adding the Model does not widen what an attacker can do there.

**Targets:** JetPack 6 and JetPack 7.

**Known so far** (read, S1 3.8).

- DDA would run Python code that comes from a model repository, with access to the GPU. The server alone is 3,795 lines. The engines that DDA has are pinned releases of public projects.
- The Model is a research release. The package calls itself 0.1.0, and the text of the repository's gate calls the model "a research release provided as is, without warranty".
- The Model and the two Base_Models are under Apache-2.0. `torch`, `transformers`, `mamba-ssm`, `triton` and `causal-conv1d` have BSD, Apache or MIT licences. The Bundle has no `NOTICE` file. That a private copy for one's own devices fits the licence is a reading and not legal advice.
- The repository is gated, with automatic approval. Its form asks for name, organization, e-mail, country and intended use, and shares them with the authors. Whoever accepts agrees "to validate its outputs before relying on them in production or safety relevant inspection decisions, and to cite the Rainier-VL paper in published work".
- The model card does not say what the weights were trained on.

#### Acceptance Criteria

1. THE feature SHALL NOT run the Model repository's code or unpickle its weights on a device in production before the owner has decided that DDA may, and under which pinning and review. [Rests on: reading, S1 3.8 and S1 6 (6) and S2 11.2, its decision D4. The owner's "yes" covered the test devices alone. State: open, O4.]
2. THE design SHALL state what is pinned and what review a new Model_Revision gets before it is offered. Without the decision these pins hold: the Model_Revision and the size and SHA-256 of every file (Requirement 4.1), an exact version of every package, and the hashes of the native packages (Requirement 5.3). [Rests on: reading, S1 6 (6), which leaves the pinning and the review to the owner; Requirements 4.1 and 5.3 for the pins that hold without the decision. State: open, O4.]
3. THE Engine_Process SHALL be confined as Requirements 4.5 and 8.2 to 8.8 say, and THE design SHALL list what the process can still reach on the device. [Rests on: reading, S1 3.5 gap 9. State: candidate.]
4. THE feature SHALL keep no credential in code, in a recipe, in a Compose file, in a log or in the environment of the Engine_Process. [Rests on: reading, S1 3.5 gap 9, which asks for a place for a Hugging Face credential, if any, and for a fixed environment of the process; inference for the rule, which the gap does not state. State: candidate. Where a credential may live is O3.]
5. THE design SHALL say who accepts the gate's terms for the product and how the acceptance is recorded, and THE documentation SHALL carry the duty to validate the Model's outputs before relying on them in production or in an inspection decision that bears on safety. [Rests on: reading, S1 3.8 and S1 6 (7) and S2 11.2, its decision D6. State: open, O5.]
6. WHERE DDA or the Portal passes the Model's files on, THE licence and the notices SHALL travel with them. [Rests on: reading and inference, S1 3.8. State: candidate.]
7. THE packages that the Engine_Environment takes from NVIDIA's package index SHALL be verified by hash, as the native Python packages are (Requirement 5.3). [Rests on: reading, S2 5.2. State: confirmed on JP6 for the one package of that target, whose checksum the test verified on the device (S3 N9).]

### Requirement 18: Access from Other Stations

**User Story:** As the owner, I want another station to use the Model on a station that runs it only after it has proved who it is, so that the Model's server is never reachable from the network without that proof.

**Targets:** JetPack 6 and JetPack 7.

**Known so far** (read on `main` at `057dedd4`, S2 9.1 and 9.2, unless marked).

- The device API has one listener: plaintext on port 5000, or, when token authentication is configured, TLS on port 5443 with the device's Greengrass certificate. Every route of the Text_Generation_API is behind the API's authorization.
- The decision is made for each request and is the same for every caller of a device. With neither form of Sign_In configured, the API asks for no credential. With token authentication, a bearer token is checked by a call to an OAuth2 introspection endpoint on each request. With local login, the token is a session token of the device, valid for 12 hours, issued to a Portal account that the Portal has synced to the device. The text-generation routes check no role.
- One route has a rule by the caller's address. `POST /mcp` refuses a caller that is not on loopback when the listener is plaintext, and from another host works only over TLS with a credential.
- DDA's engines listen on loopback only. A llama.cpp engine requires a key that the manager makes anew at each start.
- Another station can be a caller today in one way: the station HMI can be pointed at another station's API, and a person signs in there.
- `main` has no credential for a machine. A token goes to a person's account, against a user name and a password. There is no key for a station, and the TLS listener has nothing to check a caller's certificate with. A client of port 5443 must trust the device's certificate. That this certificate names no host or address of the device is inferred.
- DDA's own callers send no credential. The LLM_Inference_Node posts to port 5000 on `localhost` without one. With local login the API answers 401, and with token authentication nothing listens on that port.
- The Model's server has no authentication of its own and no option for a key (read, S1 3.2.2).
- The JetPack 6 test ran with both forms of Sign_In off, as the device was found, and started no server. So it exercised no part of this requirement (measured, S3 3).

#### Acceptance Criteria

1. THE Engine's port SHALL never be reachable from another host. [Rests on: reading, S1 3.2.2 and S2 8.2 (3). State: candidate (S3 6.1 (3): not tested).]
2. WHEN a request for the Model comes from another host, THE LocalServer SHALL let it reach the Engine_Runtime only through a Remote_Front that has authenticated the caller, and SHALL refuse a request that carries no valid credential. [Rests on: decision D4; reading, S2 9.3 (1). State: decided, that a front authenticates. Open, O1, for which front and which credential.]
3. THE design SHALL give a station an identity that can be issued, renewed and withdrawn, SHALL say who does each of the three, and SHALL say which role, if any, the Model's routes ask for. [Rests on: decision D4: the callers are other stations; reading, S2 9.3 (5). State: open, O1. S2 names three ways and chooses none: DDA's existing sign-in with an account for each station, a key for each station that the Portal hands out, and mutual TLS with the Greengrass certificates that every station holds.]
4. THE design SHALL say whether the rule is for a device, with all callers or none as the device API decides today, or for a caller, where loopback passes and another host needs a credential as `POST /mcp` does. [Rests on: reading, S2 9.3 (2). State: open, O1.]
5. DDA's own calls to the Engine, the workflow node's and the Model_Component's, SHALL work when the device API asks for a credential, with either form of Sign_In on. [Rests on: reading, S2 9.2, 9.3 (3) and 8.2 (3). State: candidate. S2 names two ways and chooses neither: the workflow reaches the Engine inside the backend process, or with a key for each start as the llama.cpp manager does, which needs a front in the Engine_Process because the server takes no key.]
6. THE design SHALL state how the credential is protected on its way between stations, and how a calling station knows the serving station. [Rests on: inference, from S2 9.1 and 9.2. State: open, O1.]
7. THE Remote_Front SHALL hold a Remote_Caller to the Adapter's list of allowed Tasks and tags (Requirement 12.3). [Rests on: reading, S2 9.3 (4): the whole Chat_Route is privileged. State: candidate.]
8. THE design SHALL set the Remote_Front's limits for the size and the time of a request and of an answer from measured values. THE Remote_Front's own health check SHALL allow for Requirement 11.1, and SHALL tell a failed request by its content (Requirement 12.6). [Rests on: reading, S2 9.4. State: open, W1 and W4.]
9. THE design SHALL state what the check of a credential costs for each request. With token authentication it is one call to the introspection endpoint. [Rests on: reading, S2 9.4. State: candidate.]
10. THE design SHALL say what a calling station uses to reach the Model: which API, and from which part of the station. [Rests on: decision D4. No source says it. State: open, O1.]

### Requirement 19: The GPU's Power-Management Standstill on JetPack 6

**User Story:** As an operator of a JetPack 6 station, I want DDA to lower the chance that the GPU's power management stands still, to notice it when it does, and to say what ends it, so that a station does not read healthy for hours while nothing can use its GPU.

**Targets:** JetPack 6. Criterion 10 extends part of it to JetPack 5 devices, on which this feature adds no Engine. Criterion 13 is of JetPack 7, where it is not known whether the Standstill can happen. Whether JetPack 6 stays a target is O9, and a fixed driver would change this requirement (O13).

**Known so far.**

- **What happened** (measured, S3 5 and S3 N1 to N3). Seven seconds after the Bundle's smoke test started, the GPU began a runtime suspend that did not finish. For 5 hours 34 minutes, until a reboot, the GPU's runtime status read `suspending` at every read, and the two tasks that had asked the GPU waited. DDA's health route answered 200 throughout, and its three models read `READY`. The test's process did not end on SIGKILL. The clean reboot did not complete: the device answered again 703 seconds after the reboot was sent, reset by its hardware watchdog.
- **The cause** (read, S4 1 and 2.2 to 2.4; it fits the measured kernel stacks and the published driver binary at every call, and was not reproduced). After 500 ms of idleness the kernel runs the driver's runtime suspend in a kernel worker that belongs to one CPU. The driver then removes a register mapping from every process that has mapped it (`alter_usermode_mappings` in `os/linux/ioctl_ctrl.c`). For each such process it tries the lock of the process's memory map without waiting. If a try fails, it waits 10 microseconds in a busy loop and starts again, with no limit and no sleep. A CPU's worker pool starts no other work while one of its workers runs. A thread that holds its process's memory map lock inside a page fault, and waits there for work that the page allocator gave to every CPU, never gets the work of that CPU. Neither side can go on, and everything that needs the GPU waits without a time limit and out of reach of SIGKILL.
- **Whose defect** (read, S4 3). It is a defect of NVIDIA's driver on this kernel, and neither of the Model nor of the test. The test met it and did not make it.
- **Where else** (read, S4 2.5 and 2.7). The loop is the same in the published drivers of L4T 36.4 to 36.5.2 and at the head of the public `rel-36` branch, and the drivers of L4T 35.1 to 35.6.1, for JetPack 5, have it too. It needs a kernel of this generation: the mainline kernel changed the page allocator's drain in 6.0 and the worker pool's bookkeeping in 6.5. Public threads on NVIDIA's developer forum from March 2023 to July 2026 show the same kernel lines for JetPack 5 and the same symptoms for JetPack 6. The public repository had no tag for JetPack 7, so that driver was not read. By NVIDIA's announcement of JetPack 7.2, that release runs a 6.8 kernel on Orin and on Thor (read, https://forums.developer.nvidia.com/t/jetpack-7-2-jetson-software-goes-agentic-with-jetson-linux-39-2/372056). A mainline kernel of that version has both changes (inferred). Whether NVIDIA's kernel of that release has them, and whether its driver still has the loop, is not known: no source has read either.
- **The kernel says nothing by itself** (read, S4 2.7). The released kernel is built without the workqueue watchdog, the hung-task detector and the soft-lockup detector.
- **DDA is exposed in the same way** wherever it keeps the GPU open (read, S4 2.6). A process for each loaded vision model holds the GPU for as long as the model is `READY`. How often DDA would meet the Standstill is not known. The test device had gone 70.9 days without one, and the public reports speak of hours to days under steady load and short memory. S4 inferred about 100,000 suspends in those 70.9 days, from a wake of the GPU about once a minute at rest. S5 corrects that rate: it was of that boot and is not a rate of the device. In the next boot the driver counted 41 cycles in 23.7 hours, and by its source a cycle is a wake of the GPU. The GPU did not wake once in the 2 hours 24 minutes before the Railgating test switched Railgating off, or in the span after it was on again (measured, S5 2.1; read for what a cycle is). So at rest a suspend follows a use of the GPU and nothing else (inferred, S5 3). Why the two boots differ is not known.
- **DDA reads the file on which the test's GPU tool hung** (read, S4 2.6). The Load_Watchdog reads the GPU_Load_File once when the backend starts, and again during long model loads. In a Standstill that read does not come back, so a backend that starts during one would stop in its start (inferred).
- **A fix for those reads is written and not merged** (read, S6 1, 3, 4, 7 and 8; nothing of it was run on a device). Pull request #254 makes every read of the GPU_Load_File on a thread of its own and gives it up after 2 seconds, and it starts no read while the GPU_Power_Status reads `suspending` or `resuming`. Three new tests, one for each place where DDA reads the file, fail on `main` and pass with the fix, by the record of the fix's commit. In them a file that never answers stands in for the kernel's wait. When S6 was written the seven checks of the pull request were green, and none of them runs those tests. Before the merge comes a check on the JetPack 6 device, from a built and deployed component (D10). By S6 9.2 that check can show the fix on a device whose file answers, and whether the GPU_Power_Status can be read from inside the backend container, where the fix looks for it and where it was not read so far. It cannot show the guarded case, a file that gives no answer, because that takes a Standstill.
- **With the fix alone the Load_Watchdog can restart the backend during a Standstill** (read and inferred, S6 5 and 10.2). The Load_Watchdog restarts the backend when the load of a model has stalled, at most 3 times in 24 hours. The code calls that self-heal. Without a reading of the GPU_Load_File the fixed watchdog goes on as it does after a read that failed, so a model that is `LOADING` during a Standstill can end in such a restart, where the watchdog of `main` would have stopped in its first read of the file (inferred). The restart cannot end a Standstill, and whether the backend's container comes back from it depends on whether one of its processes waits for the GPU at that moment (inferred). So a rule is being added to the pull request (D9): while the file gives no answer, the Load_Watchdog does not restart the backend for a stalled load. S7 states the rule and bounds it: what counts as no answer ties to what the fix already knows, a read that was given up and a GPU_Power_Status in a transition; the device reports the hold where it reports why self-heal did not act; every other rule of self-heal stays; and self-heal acts again when the file answers. How the rule is built was open on 2026-12-25: it was being written.
- **What is needed** (read, S4 2.5): the GPU's runtime suspend runs, which it does 500 ms after the GPU's last use while Railgating is on, the default; a process has mapped the GPU's register region, which a process that has initialized CUDA has (inferred); that process's memory map lock is held when the suspend tries it, and stays held; the holder waits for something that only the suspend's worker can give; and the kernel is of this generation.
- **What made it more likely** (read, S4 2.5): short free memory, huge pages in a region that a library marked for them, many threads that fault at once, and a process that opens the GPU and then loads on the CPU, as the smoke test does.
- **What can be read without waiting** (read, S4 2.8; measured for the first, S3 N2): the GPU_Power_Status, and the driver's files `is_railgated` and `gpu_powered_on`. A read of the GPU_Load_File calls into the GPU.
- **Railgating off prevents and does not recover** (inferred, S4 2.8). That it stops the runtime suspend is measured since (S5 2.2). A write to the driver's switch during a Standstill is expected to wait itself. That was not tried: the Railgating test met no Standstill (S5 3). So the setting of criterion 2 has to be in place before a Standstill, and the reset of criterion 8 cannot count on it.
- **What the Railgating test measured** (measured, S5 1 and 2.1 to 2.5, unless marked). It ran on the device of S3 at rest, with DDA's three models `READY` and no inference asked for, in three spans of 15 minutes:

  | Read in the span | Switch on, as the device had it | Switch off | Switch on again |
  | --- | --- | --- | --- |
  | The GPU_Power_Status, five reads a second | `suspended` in all 4,510 | `active` in all 4,500 | `suspended` in all 4,500 |
  | The GPU's rail, in every sample | 160 mA, which is 3.2 W | 180 mA, which is 3.6 W | 160 mA, which is 3.2 W |
  | The module's three rails together, as a mean | 7.79 W | 8.29 W | 7.79 W |
  | DDA's health route | 200 in 180 of 180 samples | 200 in 180 of 180 samples | 200 in 180 of 180 samples |

  With the switch off the runtime suspend stopped: in the 915 seconds between two reads as root, the suspended time did not grow and the driver counted no cycle. The driver's files read what its source says they should (read, S5 2.2). The cost on the GPU's rail, about 0.4 W, is one step of the reading, so the true difference is more than 0 and less than 0.8 W (inferred). The module drew about 0.5 W more, which is 6.5 percent. DDA's three models read `READY` before the test and after each span. The fan did not change. The temperatures rose by 0.2 to 0.3 degrees while the switch was off and did not fall back afterwards, so they show no effect of the switch (inferred). The two writes as root took 0.11 and 0.14 seconds. After the write back the settings read as before the test, and the GPU_Power_Status read `suspended` 0.65 seconds later, so the setting can be taken back without a reboot.
- **What the Railgating test does not show** (S5 1, 2.3, 2.4, 3 and 7). It shows the effect of the switch on the runtime suspend, and not on the Standstill: no load was made, nothing was provoked, and no inference was asked for. Nothing woke the GPU in the 45 minutes, so the span with the switch off stands against a GPU that was off all the time, and a use of the GPU with either setting was not seen. Not shown: that the Standstill cannot come with the switch off; that DDA infers with the switch off; the cost under load, where the GPU is on for much of the time with either setting, so that the difference is expected to be smaller than at rest (inferred); the cost in another power mode; the power at the plug, which also holds the carrier board, the fan and the losses of the power supply; the temperatures in a warmer place or over a longer time than a span of 15 minutes, in which a heat sink of this size may not settle; the temperatures and the fan under load; that the setting is gone after a reboot, which is from the source alone; that it holds through a deployment, a restart of the backend container, a system suspend or a change of the power mode; what a process that opens the GPU while the switch is off does once the switch is on again; who else on a station writes the switch; and any other device or release. The test measured one Jetson AGX Orin with L4T R36.5.0, and nothing for JetPack 5 or JetPack 7.
- **What the setting takes at every start of a station** (S5 2.6; nothing was set up or tried). One write as root after every boot, because the setting is a state of the driver and is lost at a reboot (read, S4 2.8). To hold for every process, the write has to come after the driver has made the switch and before the first process opens the GPU (inferred). On the test device the driver was up about 12 seconds after the boot and Docker was active 17 seconds after it, and Docker brings the backend container back by itself (measured for the times, inferred for the container). Whatever carries the write, S5 lists what goes with it: a read back, for which the switch, the autosuspend delay and the GPU_Power_Status can be read without root (measured), so that the LocalServer's health can show whether the setting holds (inferred); a time limit on the write, because a write during a Standstill is expected to wait (inferred, S4 2.8); an answer to who else writes the switch, which was not looked for; a test of what a station does, which is a reboot, a deployment, a restart of the container, an inference and a system suspend; a decision on the cost at rest, which the owner has taken with D8; and the same for the other targets, or the words that leave them out (criterion 10).
- **What could carry the write** (read and inferred, S5 2.6). S5 names three candidates in what the repository has and chooses none. The first is a unit of the host that the station's one-time setup installs, `station_install/setup_station.sh`: it stays on the host when DDA is removed, and a station that is set up already needs the setup run again. The second is the same unit, installed by the Install step of the LocalServer's component, which runs with root's rights and installs units of the host today: a removal of the component has to take the unit away, and the unit has to be started once at the deployment. The third is a line in the component's Startup step, which also runs with root's rights: after a boot the container can be up before that step runs (inferred). S5 read these places in a checkout that is not `main`. On `main` they are as S5 describes them (`recipe-arm64-jp6.yaml`, `src/host_scripts/install_nvidia_csi_service.sh` and the setup script, B). Two things look like carriers and are not, without more work. The backend container runs privileged, but whether it can write the host's switch was not read, and it would put a setting of the host into the application. NVIDIA's `jetson_clocks` writes the same switch and in its next line sets the GPU's lowest frequency to its highest, which is another setting with a cost that was not measured.
- **Measures that S4 lists and this document does not turn into requirements** (read, S4 2.8). A higher `vm.min_free_kbytes` and the system-wide settings of transparent huge pages lower the rate and remove no condition that is needed. Keeping the GPU in use while a process loads covers that load alone, and whether it holds off the suspend at all is not known. A changed driver, whose retry sleeps, is the substance of a report to NVIDIA and not a thing for DDA to ship (O13).

#### Acceptance Criteria

1. THE design SHALL treat the Standstill as a risk of the platform for every process of DDA that keeps the GPU open, the vision models among them, and not of the Engine's start alone. [Rests on: reading, S4 2.2, 2.6 and 2.10 (1), which corrects S3 N1. State: candidate.]
2. WHERE a JetPack 6 device runs GPU work of DDA, THE GPU's Railgating SHALL be off, set anew at every start of the device. THE write of the switch SHALL have a time limit, and THE setting SHALL be read back after it. THE design SHALL name what carries the write and when in the start of a device it runs, and SHALL say what else on a station writes the switch. [Rests on: decision D8 for the first sentence; reading, S4 2.8 and 2.10 (2): it is the one measure that removes a needed condition for every process, and it needs root on the host; measurement, S5 2.2 and 2.3: with the switch off no runtime suspend ran in 915 seconds at rest, and the module drew about 0.5 W more; for the other two sentences, measurement and inference, S5 2.6, and decision D8, which leaves the carrier to the design. State: decided on a recommendation for the first sentence, with its effect at rest measured by W2. Not shown: that the Standstill cannot come with the switch off (S5 3). Candidate for the other two sentences: nothing was set up. That the setting holds through what a station does, and that DDA infers with it, waits for W5.]
3. THE Engine_Process SHALL run without transparent huge pages. [Rests on: reading, S4 2.4, 2.8 and 2.10 (3), which keeps this point of S3 N1 and corrects its ground. S4 2.8 names the call for it, `prctl(PR_SET_THP_DISABLE)`, whose setting a process passes on to what it starts. State: candidate. It takes away the page fault that stood still in the test and lowers the rate. It does not end the risk, and its cost in speed is not measured.]
4. WHERE the Engine's libraries allow it, THE Engine SHALL NOT have the GPU open while it loads on the CPU. [Rests on: reading, S4 2.8 and 2.10 (4). State: candidate. Whether the libraries allow that order is to be tried.]
5. THE check before a load (Requirement 10) SHALL look at free memory and not at `MemAvailable` alone, and SHALL count a step that reads many gigabytes right before a load, such as the checksum of the Model's files, as lowering it. [Rests on: measurement, S3 N1: `MemAvailable` read 19.5 to 21.2 GiB while free memory was 0.4 to 0.6 GiB, and the copy of the model files took free memory from 4,109 MiB to 588 MiB; reading, S4 2.5 and 2.10 (5). State: candidate.]
6. THE health of the LocalServer SHALL read the GPU_Power_Status, and SHALL take a status of `suspending` or `resuming` that lasts for seconds as the Standstill. No health or watch thread of DDA SHALL read the GPU_Load_File, run `tegrastats` or call into the GPU without a guard, and THE Load_Watchdog's reads of the GPU_Load_File SHALL get such a guard, the one at the backend's start first. WHILE the GPU_Load_File gives no answer, THE Load_Watchdog SHALL NOT restart the backend for a model load that has stalled. [Rests on: measurement, S3 N2: the read of the GPU_Power_Status needs no root and came back at once at every read, where the read of the GPU_Load_File hung; reading, S4 2.6, 2.8 and 2.10 (6), which confirms S3 N2 and adds DDA's own read; for the third sentence, decision D9, and reading, S6 5 and 10.2: with the guard alone such a restart can follow during a Standstill, which it cannot end. State: candidate for the first two sentences. The guard of the second is written for all three places that read the file, in the pull request of W3, and is neither merged nor tried on a device (S6 4 and 11). Decided on a recommendation for the third sentence: its rule is being added to the same pull request (W3, S7).]
7. A stop of the Engine SHALL meet Requirement 9.5. [Rests on: measurement, S3 N3; reading, S4 2.3 and 2.10 (7). State: candidate.]
8. THE design SHALL name the reset of the device that ends a Standstill, who triggers it, and what the operator is told. The ordinary reboot ends through the hardware watchdog after about twelve minutes, and DDA comes back by itself after it. [Rests on: measurement, S3 N3 and N10; reading, S4 2.8 and 2.10 (8): by the kernel's source, the shutdown of the devices waits for the GPU's suspend to end, so a reboot stands there until the watchdog resets the device (inferred). State: candidate. Not tried: the kernel's emergency restart, which skips the device shutdown, and taking the worker's CPU offline, which S4 names as a candidate for a recovery without a reboot.]
9. THE design SHALL NOT forbid polling the GPU during a load as a cause of the Standstill. It SHALL forbid it in a thread that must not hang. [Rests on: reading, S4 2.4 and 2.10 (9), which replaces the third point of S3 N1. State: candidate.]
10. THE design SHALL hold the criteria of this requirement that do not concern the Engine alone, which are 1, 2, 6, 8, 9 and 11, for JetPack 5 devices as well, until it is shown otherwise. [Rests on: reading, S4 2.7 and 2.10 (10): the same holds for JetPack 5. This feature adds no Engine there (D1), so the criteria on the Engine have no subject there. State: candidate. Whether these measures are taken for JetPack 5 devices as part of this feature is O16. D8 decides criterion 2 for JetPack 6 stations alone, and S5 measured nothing on a JetPack 5 device.]
11. WHILE a Standstill is detected, THE LocalServer SHALL say so on its health and status surfaces, and SHALL NOT report as usable a model that needs the GPU. [Rests on: inference, from S3 N2 and S4 2.10 (6). State: candidate.]
12. THE design SHALL NOT make the remedy depend on the rights of the Engine's container. A privileged container is exposed in the same way, and a container without privileges cannot switch Railgating and can read the GPU_Power_Status. [Rests on: reading, S4 2.5 and 2.8, which settles what S3 N8 left unknown; inference for what such a container can read. State: candidate.]
13. THE design SHALL NOT assume that the JP7_Target is free of the Standstill, and every Device_Validation on the JP7_Target SHALL record the GPU_Power_Status throughout. [Rests on: reading, S4 2.7: the JetPack 7 driver was not read; inference, S3 7. State: open, W1 and O9.]

### Requirement 20: Existing Behaviour Is Preserved

**User Story:** As a maintainer, I want everything that works today to work the same after the Model is added, so that the feature cannot break a deployed fleet.

**Targets:** JetPack 6 and JetPack 7.

#### Acceptance Criteria

1. THE feature SHALL NOT change what the LocalServer and the Portal do for a Target_Architecture other than `arm64_jp6` and `arm64_jp7`, with two exceptions that this document names: Requirement 19.10 for JetPack 5 devices, and criterion 4 for a target that is built from the image inputs of a supported target. [Rests on: decision D1. State: decided for the rule. The two exceptions have their own states. Whether the first belongs to this feature is O16.]
2. WHILE no Model is deployed to a device, THE LocalServer of a supported target SHALL load, serve and report its vision models and its vLLM models as before the feature, apart from what Requirement 19 adds for a Standstill. [Rests on: inference, from S1 3.5 gap 3 and S2 8.1 row 17. State: candidate.]
3. IF the Engine_Runtime fails to start, THEN THE LocalServer SHALL log the failure, and SHALL start the vision stack, the vLLM runtime and every existing route all the same. [Rests on: inference, as criterion 2. State: candidate.]
4. WHERE a build target shares its image inputs with a supported target, as `arm64_nvidia` shares those of JetPack 7 on `main`, THE design SHALL say what that target's image gains, and THE feature SHALL NOT offer the Model on that target until the owner names it a target and a Device_Validation of each kind has passed on it (Requirements 2.1 and 22.1). [Rests on: decision D1; reading of `main` (B), which corrects S1 3.1.3 for the list of vLLM architectures; inference. State: open, O12.]

### Requirement 21: Build Rules and Baselines

**User Story:** As a maintainer, I want the feature built under the repository's build rules, so that no gate fails late and no baseline goes stale.

**Targets:** JetPack 6 and JetPack 7. Criterion 3 is of JetPack 6 only.

**Known so far.** The Steering is `.kiro/steering/builds.md` on `main` (B). S1 5 says that whatever is built must follow it.

#### Acceptance Criteria

1. THE component builds of the feature SHALL run one variant at a time, and no Portal deploy SHALL run while a component build runs. [Rests on: reading, the Steering (B) and S1 5. State: decided, as a rule of the repository.]
2. WHEN the feature changes a file that a baseline pins, such as a backend Dockerfile, `src/docker-compose.yaml`, a recipe, `src/backend/requirements.txt`, `station_install/setup_station.sh` or a pinned build script, THE same commit SHALL update the baseline and say which one and why, and no test SHALL be weakened or deleted for it. [Rests on: reading, the Steering (B) and S1 3.5 gap 2. State: decided, as a rule of the repository.]
3. WHERE the Engine_Environment is installed by `src/backend/Dockerfile.jp6`, every pip command SHALL name its list of pinned packages, a version SHALL change in the lists, and the build's check of the lists SHALL keep failing a build whose image holds anything that the lists do not name. THE design SHALL say how the packages of the Engine_Environment are listed. [Rests on: reading, the Steering (B). State: decided, as a rule of the repository. How the packages are listed is a candidate.]
4. WHERE the feature adds a build context that holds Python sources, THE context SHALL get a `.dockerignore` with the two lines that keep Python bytecode out. [Rests on: reading, the Steering (B). State: decided, as a rule of the repository.]
5. THE security gates of the build SHALL pass with the feature's new packages and layers, and SHALL NOT be overridden or given a suppression for them. [Rests on: reading, S1 3.5 gap 2 and the Steering (B). State: candidate.]
6. WHEN a change of the feature runs on a device, it SHALL be verified on a real device of each architecture that it touches before it is committed, and the commit SHALL say what was verified on which kind of device (Requirement 22). [Rests on: reading, the Steering (B) and S1 3.5 gap 10. State: decided, as a rule of the repository.]

### Requirement 22: Validation on Devices

**User Story:** As a QA engineer, I want the Model validated on a real device of each target, with the figures that the design waits for, so that every time limit, memory figure and result view rests on a measurement.

**Targets:** JetPack 6 and JetPack 7. The second sentence of criterion 3 is of JetPack 6 only.

**Known so far.**

- The Bundle_Validation (S2 and S3) is not the Feature_Validation, the device check that the Steering asks for before a commit. That check comes with the implementation (read, S2 1).
- The JetPack 6 test had the repository's 22 sample pictures, 8 with an anomaly and 14 without (read, S2 4.1). It reached no step that sends a request.

#### Acceptance Criteria

1. THE feature SHALL be validated on a real device of the JP6_Target and on a real device of the JP7_Target, each with a component that was built and deployed, before the change is committed. This is the Feature_Validation. [Rests on: reading, the Steering (B) and S1 3.5 gap 10. State: decided, as a rule of the repository. The check itself comes with the implementation (W5).]
2. THE Bundle_Validation of a target SHALL measure and record each figure of the table under "What waits for a test or for work in flight". [Rests on: reading, S2 8.1 and S3 6.3. State: open, W1 and W4.]
3. A Device_Validation of either kind SHALL record the GPU_Power_Status at least once a second, and free memory and the setting of transparent huge pages before the run, and SHALL have a rule for a load that stands still: what is read first, and what the tester may then do. WHERE the target is the JP6_Target, it SHALL record the GPU_Power_Status several times a second, and the setting of Railgating before the run. On the JP7_Target the first sentence holds until Requirement 19.13 is settled. [Rests on: inference, S3 7 (2), (3) and (16), which propose it for the JetPack 7 test; reading, S4 2.9, for a second try on JetPack 6. State: candidate.]
4. Every Device_Validation SHALL include a read that shows whether DDA can still infer, because DDA's health and its models' states cannot show a GPU that stands still. [Rests on: measurement, S3 N2; inference, S3 7 (13). State: candidate.]
5. THE Feature_Validation SHALL cover Requirement 18 on a device with each form of Sign_In on, and from a second host: what an authenticated hop adds to a request, whether another station reaches the listener, and how the workflow node behaves once it sends a credential. [Rests on: reading, S2 9.4; measurement, S3 3: Sign_In was off on the test device. State: open, O1 and W5. Switching Sign_In on changes a configuration of DDA on the device.]
6. THE feature SHALL add tests beside the suites that `main` has for the text-generation runtimes and for the Text_Generation_API, to the Portal's backend and frontend tests and to the on-hardware harness, and SHALL update the baselines that its changes touch. [Rests on: reading, S1 3.5 gap 10. State: candidate.]
7. WHERE the owner supplies pictures of their own parts, a Device_Validation of either kind SHALL use them for the answers and for the Verdict. [Rests on: reading, S2 11.3 T5. State: candidate. None was supplied for the JetPack 6 test.]
8. THE records of a Device_Validation in tracked files SHALL name the kind of device and the versions of its software, and SHALL hold no address, host name, login or account number. [Rests on: inference: the repository is public. State: candidate.]

### Requirement 23: Documentation

**User Story:** As a user of DDA, I want the documentation to say what the Model needs, what it answers and what its limits are, so that I can decide where to use it.

**Targets:** JetPack 6 and JetPack 7. Criterion 4 is of JetPack 6 only.

#### Acceptance Criteria

1. THE feature SHALL document the Model in the README's section on LLMs, in `docs/user-guide/07-models.md` and `08-workflows.md` and in `docs/multi-runtime-inference.md`, and SHALL add a validation guide beside `test/on-hardware/jp6_vllm_validation.md` and `jp7_vllm_validation.md`. [Rests on: reading, S1 3.5 gap 11. State: candidate.]
2. THE documentation SHALL state for each target whether the Model is offered there, the disk and the memory that the Model needs, the Decode_Tier, what the first request after a start costs, and the measured time of each Task, so that a reader can judge whether a cycle time is in reach. [Rests on: inference, from Requirements 2, 3.9, 6.7, 9.3 and 10; reading, S2 8.1 row 8, for the cycle time. State: open, W1 and W4.]
3. THE documentation SHALL state the limits that the model card names and that DDA does not remove: one request at a time, a Verdict that is not calibrated for a new line out of the box, what the server's cache does and what DDA sends against it, and the duty to validate outputs (Requirement 17.5). [Rests on: reading, S1 3.2.2, 3.2.3 and 3.8. State: candidate.]
4. THE documentation for JetPack 6 SHALL describe the Standstill, the host setting of Requirement 19.2 with its cost, how the LocalServer shows a Standstill, and the reset that ends it. [Rests on: inference, from Requirements 19.2, 19.8 and 19.11, whose candidates S4 2.10 states; decision D8, by which the setting is required; measurement, S5 2.3, for its cost at rest. State: candidate. The cost at rest is measured by W2: about 0.5 W for the module. Under load and at the plug it is not measured.]
5. THE documentation SHALL say how another station is given access to the Model and how it loses that access (Requirement 18.3). [Rests on: decision D4; reading, S2 9.3 (5). State: open, O1.]

## What waits for a test or for work in flight

| # | What | State on 2026-12-25 | What waits for it |
| --- | --- | --- | --- |
| W1 | The Bundle_Validation on a JetPack 7 device. | Prepared, not run. Its gate, which stood before the first contact with the device, is open since 2026-12-25. Which JetPack 7 release the device then runs can depend on O9. | The go or no-go of JetPack 7 (Requirement 2.1). Every criterion of Requirement 7. For JetPack 7, every figure of the table below (Requirement 22.2). Whether the Standstill can happen there (Requirement 19.13). For JetPack 7, also what the criteria that are confirmed on JetPack 6 still lack, as the Introduction says. |
| W2 | A small test on the JetPack 6 device with the GPU driver's Railgating switched off. | Ran on 2026-12-25, at rest and with no load (S5). Its result counts for as long as JetPack 6 stays a target (O9). | Nothing waits for it any more. Its figures are in Requirements 2.1, 19.2 and 23.4: with Railgating off the GPU_Power_Status stayed `active` and the suspended time stopped growing, and the GPU's rail drew about 0.4 W more idle and powered. What it does not show is under "Known so far" on the Standstill. |
| W3 | A fix for DDA's own reads of the GPU_Load_File, as a pull request. | Pull request #254, open and not merged (S6). When S6 was written its seven checks were green, and no check runs the tests of the fix, whose evidence is local runs (S6 7 and 8). A further rule is being added to it (D9, S7). Before a merge comes a check on the JetPack 6 device, from a component that was built and deployed (D10). That check needs a device that stays on JetPack 6 (O9). | The second and the third sentence of Requirement 19.6. Until it is merged, a backend that starts during a Standstill is expected to stop in its start (inferred, S4 2.6). |
| W4 | A second Bundle_Validation on JetPack 6, with the Model loaded and with Railgating off, as D8 asks of a JetPack 6 station. | Not asked for (O10). It needs a device that stays on JetPack 6 (O9). | The go or no-go of JetPack 6, and for the second ground of the no-go the trial of Railgating off under a load of the Model (Requirement 2.1). For JetPack 6, every figure of the table below (Requirement 22.2). |
| W5 | The Feature_Validation, with Sign_In on and from a second host, and on JetPack 6 with Railgating set as Requirement 19.2 asks. | Comes with the implementation. | Requirements 19.2, 22.1 and 22.5. |

The figures that are missing, with the criteria that take them. "Not obtained" means that the JetPack 6 test ended before the step that measures the figure (S3 3). A criterion in the column "Feeds" names in its State what it waits for: W1 where it holds for JetPack 7, and W4 where it holds for JetPack 6 and the JetPack 6 column does not start with "Measured".

| Figure | Feeds | JetPack 6 | JetPack 7 |
| --- | --- | --- | --- |
| Whether the smoke test passes and the loaded Model fits | 2.1, 3.1, 5.1, 5.4, 6.1 | No verdict: the load did not complete | Not run |
| The Decode_Tier in the process that built the model and generated | 2.3, 6.7, 7.6 | The lowest tier by the probes before the load. Not obtained from a process that generated | Not run |
| The time from the launch to the first answer of `/health`, with an empty and with a filled Kernel_Cache | 9.4 | Not obtained | Not run |
| What the first request after a start costs | 9.3 | Not obtained | Not run |
| The memory at the peak and at rest on unified memory, and whether it comes back after a stop | 1.6, 10.1, 10.2, 16.5 | Not obtained for a loaded Model | Not run |
| The time of each Task, as median and 95th percentile, and what `od` and `anomaly` cost after `seg` | 12.12, 13.8, 18.8, 23.2 | Not obtained | Not run |
| What the five answers contain on real pictures, with the gate as it is and with the Verdict forced | 12.5, 12.8, 15.4 | Not obtained | Not run |
| The Verdict on defective and on clean pictures without calibration | 14.3 | Not obtained | Not run |
| What the server's caches do, and which cache tag DDA sends | 12.4 | Not obtained | Not run |
| Whether answers are the same from run to run, across restarts and for another user | 14.6 | Not obtained | Not run |
| How bad requests and two callers behave, and how long `/health` takes while a request runs | 8.7, 11.1, 18.8 | Not obtained | Not run |
| Whether the server listens on the address that it is given and opens no second listener | 8.2 | Not obtained: no server was started | Not run |
| Whether the Engine runs with read-only files, no network and a fixed environment | 4.5, 8.3, 8.6, 8.8 | In part: up to the start of a load | Not run |
| Whether `torch` reaches the GPU from a container without privileges | 8.4 | Yes, for queries about the GPU. Not for a loaded Model | Not run |
| Whether the Engine's libraries resolve under the backend container's mount of the host's `/usr/local/cuda` | 5.9, 7.5 | Yes. Triton's compile under the mount was not tested | Not run |
| Whether the Engine reaches the GPU as a user of its own, and with which group | 8.5 | Not obtained | Not run |
| The seconds from the stop signal to the exit, and whether a load right after an unload is safe | 9.5, 9.6 | Not obtained | Not run |
| DDA's health and its models' states beside the loaded Model, while DDA infers | 10.4 | Not shown: the vision models did no work during the test | Not run |
| Whether Triton compiles its kernels in the Engine_Environment, and under the backend's mount | 5.7, 5.9, 6.6, 7.3 | Not obtained: nothing generated, so Triton compiled nothing | Not run |
| Whether the Hugging Face cache's layout satisfies the loader with no network | 3.8 | Not shown: the load did not complete | Not run |
| The size of the Engine_Environment, and what the image lacks for it | 5.2, 6.2 to 6.4, 7.1, 7.2 | Measured: 2.7 GB, built in 91 seconds. The image lacks cuDSS, a trust path for OpenSSL and a newer `setuptools` | Not run |
| The sizes of requests and of answers | 18.8 | Not obtained | Not run |

## Open Decisions

The decisions that remain for the owner, each with what is known and with what waits on it. O8, on Railgating on JetPack 6, is not among them any more: the owner decided it on 2026-12-25, and it is D8. The other decisions keep their numbers.

| # | Decision | What is known | What waits on it |
| --- | --- | --- | --- |
| O1 | The mechanism by which another station proves who it is: which front, which credential, a rule for a device or for a caller, and what a calling station uses to reach the Model. | D4. The paragraph "Known so far" of Requirement 18, and the three ways of Requirement 18.3. For the front, S2 9.3 proposes a listener of DDA with DDA's authorization; the owner has not chosen it. Nothing in the choice waits for a device test (S2 9.4). | Requirements 18.2 to 18.4, 18.6, 18.10, 22.5 and 23.5. |
| O2 | Confirm two readings of "full results": that it includes deployment through the Portal, and that the way to it is a managed engine. | Both were read so. The owner was told the first and has not corrected it. For the second: in S1 6 (3), "full results" is the third stage of the managed engine that S1 5 recommends, and deployment through the Portal is its second. The owner did not name the way in words. | Requirements 1.3, 1.7 and 16. |
| O3 | Where the Model's files come from in production, and where a Hugging Face credential may live: nowhere, in the Portal, on the build fleet, or on devices. | Upstream is gated. A copy can serve as a staging source that is copied once into AWS storage, as a direct source for devices, or as a source at image build time (S1 3.7). The Base_Models need no credential. Who accepts the gate's terms is O5. | Requirements 3.3, 3.5, 16.2 and 17.4. |
| O4 | Whether DDA in production may run the Model repository's code and unpickle its weights, and under which pinning and review. | The owner's "yes" covers the test devices alone, and it did not cover a privileged container with the host's `/dev` (S2 7.3), which a process inside the backend container has (O7). The paragraph "Known so far" of Requirement 17. Requirement 17.2 names the pins that hold without the decision. | Requirements 17.1 and 17.2, the hashes of the other packages in Requirement 5.3, and with them every use on a device in production. |
| O5 | Who accepts the gate's terms for the product, and how the acceptance is recorded. | Requirement 17 quotes the terms. Whether DDA fetches from the gated repository on a user's behalf belongs to O3 (S1 3.8). | Requirement 17.5. |
| O6 | Whether the OCR add-ons are in scope. | They are two modules that run on the CPU and need `rapidocr`, `onnxruntime` and `rapidfuzz`. Through the Python API they put a line with the text that was read in the picture in front of a question. The server's five Tasks do not use them (S2 4.4). | Requirement 5.10. |
| O7 | Whether the Engine_Environment ships inside each target's LocalServer image, or as a unit of its own with a component and a container of its own. | S1 5 recommends the first, because it keeps one deployment unit, and names the second as the fallback if the environment makes the image too large. Measured on JetPack 6: 2.7 GB, or 2.1 GB without the two kernel packages, and 36 MB for cuDSS. A process inside the backend container has the rights of a privileged container and the host's `/dev`. The owner's consent for the device test did not cover running the Model's code so (S2 7.3), and whether DDA may in production is O4. | Requirements 1.7, 5.2 and 8.4, and the image size and the build time of every device of a target. |
| O9 | What the owner's remark after the Standstill is about, "I can upgrade to JP 7.2.x and it may be fixed", and whether JetPack 6 stays a target as it is. | Which device is meant is not said, and the owner had not said more by 2026-12-25. If it is the JetPack 6 device, an Orin: on `main` the JP7_Target is a Jetson Thor on JetPack 7 (L4T R38, or R39 from JetPack 7.2), and an Orin on JetPack 7.2 gets no recorded Target_Architecture, because the JetPack 7 build targets Thor's GPU (`README.md`, section 7.6, B; S2 3.2). The upgraded device is then a device of neither target, and supporting it is a new target, as the laptop of O12 would be. If it is the JetPack 7 device, it stays a device of the JP7_Target. By NVIDIA's announcement, JetPack 7.2 runs a 6.8 kernel on Orin and on Thor, and a mainline kernel of that version is past the generation that the cycle of the Standstill needs (inferred; Requirement 19, "Where else"). That holds for the cycle that the test met, in which the holder of the memory map lock waits for work of the CPU on which the suspend runs. S4 2.2 names a second way in which the driver's loop goes on without end: the holder waits for the GPU's power transition itself. Nothing in that cycle waits for other work of that CPU, so the two changes of the kernel that "Where else" names do not bear on it (inferred, from S4 2.2 and 2.5). Whether NVIDIA's libraries take that way is not known (S4 2.2). No source has read a driver or a kernel of JetPack 7 (S4 2.7 and 5), so it is not known whether the Standstill can happen there. D1 names both targets and stands until the owner changes it. | For the JetPack 6 device: Requirement 1.1 and the whole of Requirements 2, 6 and 19; W4 and the check on a device of W3, which need a JetPack 6 device; and the figures of W2, which are of that device. For the JetPack 7 device: W1 and Requirement 19.13. |
| O10 | Whether a second Bundle_Validation on JetPack 6, with the Model loaded, is wanted. | It is what turns the no-go into a go, or does not, and it gives the figures for JetPack 6. A Standstill takes the GPU from every user of the device until a reset, so root, the reset and the time without the GPU are agreed beforehand (S4 2.9 and 4). The owner has not asked for one. | Requirement 2.1 for JetPack 6, and every figure of W4. |
| O11 | Whether the lowest Decode_Tier is enough on JetPack 6, or the full tier is required. | With the wheels of today the Engine gets the lowest tier. The full tier needs a `mamba_ssm` that is built for the purpose, which was not tried. What the lowest tier costs for each request is not measured. | Requirements 2.3, 6.7 and 6.8. |
| O12 | Whether the third test device, a laptop with an NVIDIA GPU on arm64, is a target of support or a test device only. | D1 names two targets. On `main` a target for arm64 devices with an NVIDIA GPU that are not Jetsons exists, `arm64_nvidia`, and its component is built from the JetPack 7 image inputs (B). Whether the laptop is such a device is not said in the sources. An Orin that is upgraded to JetPack 7.2 would be a second case of a device outside both targets (O9). | Requirements 1.1 and 20.4. |
| O13 | Whether to report the driver's defect to NVIDIA. | S4 4 (2). A public thread on JetPack 6 is open, and NVIDIA's staff ask for a cause and for a case that reproduces it. S4 has the cause, with the lines of the source. | Nothing in this document waits. A fixed driver would change Requirement 19. |
| O14 | Whether to ask the Model's authors about results on a Jetson, a package that vLLM can serve, and weights in safetensors format. | The authors report two workstation GPUs and no Jetson (S1 3.2.1 and S2 4.4). Which `mamba_ssm` they run with is not known (S3 N4). | Nothing in this document waits. An answer could change Requirements 4, 6.7 and 7. |
| O15 | Whether a calibration for each camera is required before a Verdict is used, or is an option. | The model card says that the Verdict is not calibrated for a new line out of the box. The test obtained no Verdict. | Requirement 14.3. |
| O16 | Whether the measures against the Standstill that concern all GPU work of DDA are taken for JetPack 5 devices as part of this feature. | D1 names two targets, and this feature adds no Engine on JetPack 5. The drivers of L4T 35.1 to 35.6.1 have the same loop, and the public reports with the same kernel lines are of JetPack 5 (S4 2.7 and 2.10 (10)). The measures are those of the criteria that Requirement 19.10 names. None was tried on a JetPack 5 device: D8 decides Railgating off for JetPack 6 stations alone, and S5 measured one JetPack 6 device. | Requirements 19.10 and 20.1. |
