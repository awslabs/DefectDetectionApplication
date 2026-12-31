# Implementation Plan: Rainier-VL managed engine

## Overview

This list says how the managed Rainier-VL engine of `design.md` is built, checked on devices and brought to `main`. The eight parts below hold for every task.

### What the list is

- The list carries out `design.md` beside it, for the criteria of `requirements.md`, in the six stages of DD28 and in their order. A group before stage 1 holds the start. A group after stage 6 holds the offer, what the work leaves behind and the merge into `main`.
- Nothing of the list is carried out before the owner's word to start (task 1.1). The list was written without code, without a build, without a device and without a call to an AWS account, and every box is open.
- The order of the list is an order in which each task can be done and checked when the tasks before it are done. The Task Dependency Graph says which tasks may run side by side. A build and a task on a device never run beside another build.
- The design read `main` at `4e268624`. The spec branch has held `main` at `9f9230e5` since then. Task 1.3 reads every cited file again at the commit that the work starts from (Req 1.4).
- Where the design is silent, the Notes name the reading that the list takes. Where a task needs the owner's word, the task is marked. What the owner decides for the whole list is under "Open decisions of the plan". The Coverage section shows, for each criterion of the requirements and each choice of the design, the tasks that carry it out, or says why none does.
- How a task names what it carries out. `Design:` names parts of `design.md`: `DDn` is a choice of the design; `§n` is section n of "Components and interfaces", with the module or the paragraph behind it; a name in double quotes is another section of the design, with the row or the paragraph in brackets; `Feature_Validation step n` is a step of the testing strategy; `ODn` and `Dn` are decisions of the owner. `builds.md` is `.kiro/steering/builds.md`, which the two documents call the Steering. `_Requirements:` names the criteria of `requirements.md` that the task carries out, and `Req n.m` names one in a sentence. `Check:` says how the task is checked, with the names of the part "Check commands".

### Branches, and how the feature reaches `main`

The feature reaches `main` once, at the end, by the merge of task 45.2. That keeps D7 as DD23 reads it, with nothing of the feature on `main` before it is fully implemented, and it needs no word of the owner before the end. Whether the stages reach `main` one by one instead is the owner's, and is open decision P1.

1. **The spec stays on `spec/rainier-vl-engine-support`** until the feature is fully implemented (D7). On that branch only `.kiro/specs/rainier-vl-engine-support/` changes: the ticks of `tasks.md`, `verification-notes.md`, and corrections of the three documents. It takes `main` in by a merge before each push.
2. **The code is written on branches of its own, cut from `main`.** `feat/rainier-vl-engine` is the integration branch. Stage n has a work branch, `feat/rainier-vl-engine-stage<n>`, cut from the head of the integration branch when the stage begins.
3. **The work branch is pushed.** The Build Fleet builds from GitHub, from a branch, a tag or the 40 characters of a commit (README, "4.2 Start a Build"). Every build of a stage names the commit, not the branch.
4. **A pull request from the work branch into the integration branch** runs the checks that `main` runs for every pull request: the job "Run the suites that need no image", the tests of the device's web UI, and the path check. CodeQL runs only for a pull request into `main`, so it first runs at the end.
5. **A stage reaches the integration branch by a merge commit, and only when the stage is done.** That merge is what `builds.md` calls the commit: its message and the pull request say what was verified on which kind of device, from which built component, and what was not verified. So the integration branch holds whole stages only, each checked on devices.
6. **`main` is taken in at fixed moments:** into the integration branch when a stage begins, and into the work branch before the first build of the stage's round if `main` has moved. Not during a round. A merge of `main` that touches a file that a baseline pins writes the baseline anew in the merge commit and says so.
7. **Nothing of the feature reaches `main` before stage 6 is done.** Then the spec branch is merged into the integration branch, `main` is taken in, and one pull request into `main` carries the code and the spec. Its merge needs the owner's word (task 45.2).
8. **No branch is pushed with force.** No branch name, commit message or pull request holds a value that `builds.md` keeps out of tracked files.

### Builds and device checks

**What a stage asks for.** A stage that changes what runs on a device ends with a round. The round builds the stage's candidate commit for all seven LocalServer variants and checks each build on a device. Stages 1, 2, 4, 5 and 6 have a round, which is DD28 with the owner's decision on OD11 (D42). Stage 3 changes the Portal and the Staging_Tool alone: it builds no LocalServer and checks the component that the Portal publishes on a device of each target. Whether two stages may share a round is open decision P6.

| What | Builds of a LocalServer | Checks on a device | Portal deploys |
| --- | --- | --- | --- |
| A round of stage 1, 2, 4, 5 or 6 | 7: JP6, JP7, AMD64, AMD64_NVIDIA, JP5, generic ARM64, ARM64_NVIDIA | 7: the stage's part of the Feature_Validation on a JetPack 6 and on a JetPack 7 device, and the check of OD11 on a device of each of the five other architectures | 1, before the first build; none in stage 2, which changes nothing that the Portal runs |
| Stage 3 | 0 | 2: the Portal's Model_Component on a JetPack 6 and on a JetPack 7 device | 1 |
| The whole list, where no check forces a change | 35 | 37 | 5, and one more after stage 6 where the validating Portal's map of floors changes (task 43.1) |

Each change that a check forces after a build of the round adds a build and a check of every variant that was built before the change. The list therefore puts first what can force a change.

**The order inside a round.**

1. The gate: every suite that the stage touches is green at the candidate commit, the baselines are current, the guard suite passes, `edge-cv-portal/infrastructure/cdk.out` is moved aside, and the stage's diff against the commit of `main` that the branch holds changes nothing under `src/backend/alembic/` (DD23).
2. The Portal deploy of the stage, where the stage changes the Portal. It ends before any build starts, and `cdk.out` is moved aside after it.
3. The JP6 build, then the stage's steps of the Feature_Validation on a JetPack 6 device. JetPack 6 comes first, as in DD28.
4. The JP7 build, then the stage's steps on a JetPack 7 device.
5. Where a step forced a change: a new candidate commit, and the round begins again for the variants already built. In stage 2 the steps that can change `src/docker-compose.yaml`, which every variant carries, come first on each target: the first start of the Engine's service with the settings that no test tried (step 1 of the Feature_Validation), and on JetPack 7 the Engine's own user with two groups (step 8, OD3).
6. The five other architectures, each built and then checked: AMD64, AMD64_NVIDIA, JP5, generic ARM64, ARM64_NVIDIA. The short builds come first, so that a fault in shared code shows at the lowest cost. ARM64_NVIDIA comes last: it is the longest, and it shares its Dockerfile and its lists with JP7, whose build has passed by then.
7. The record in `verification-notes.md`, and the merge of the stage.

Every variant's last build and device check are of the stage's last candidate commit.

**One build at a time, over all sessions.**

- A build is started only when no other runs. Before each start: the Builds page of the Portal that builds shows no job that runs or waits, of this work or of another; on a machine that builds by hand, `pgrep -af "gdk component build"` and `pgrep -af "build-custom.sh"` print nothing; and no Portal deploy runs (`builds.md`, "Before dispatching any build").
- One request names one target. The next build is requested when the one before has ended and, for the two targets, when the steps that can change the candidate have passed. For the four Build Fleet variants of the other architectures one request may name all four, because the Portal runs its jobs one after another (README, section 4.2).
- The generic ARM64 component is no target of the Build Fleet (README, section 4.2). It is built by hand with `./gdk-component-build-and-publish.sh aarch64 cpu` in a working tree on an arm64 machine that the owner names, while no job of the Build Fleet runs or waits.
- No Portal deploy runs while a build runs, and this work starts none while another session's build runs.
- A build takes one to two hours for a target that compiles ONNX Runtime, and about two and a half hours for JP7 when its installs run again (`builds.md`). The Engine's layer stands after the vLLM layer and before the copy of the backend's code, so on a build server that keeps its layers a later stage builds from the copy of the backend's code on.

**What a device check holds.**

- On the two targets: the steps of the Feature_Validation that the stage's code makes possible, which the stage's tasks name, from a component that the Build Fleet built and that was deployed. Throughout: the GPU_Power_Status at least once a second, and on JetPack 6 several times a second with the Railgating switch before, during and after; free memory and the setting of transparent huge pages before each run; the rule for a load that stands still; and a read that shows that DDA still infers (Req 22.3, 22.4, 19.13).
- On a device of another architecture (OD11): the stage's built and deployed LocalServer; the on-hardware harness's existing stages for the device's capabilities; requests with each form of Sign_In that the device has on; the GPU-status route; the web UI and the HMI; and the backend's health for a sustained time, with the container's restart count and start time unchanged.
- A hot patch may help to find a fault. It is no check: a check counts only from a built and deployed component (`builds.md`).

**What a record and a pull request say.** The record of the builds and the device checks is `.kiro/specs/rainier-vl-engine-support/verification-notes.md`, which task 1.4 makes beside this list. A record and a pull request say: the kind of device and the versions of its software; the variant and the commit that was built, and never the version number that an account gave the build; what was exercised, with the figures in the record's own words; and what was not verified. No route, login, account or name of a device, and no line of a raw output (Req 22.8).

### How large one task is

A task for each file could not be checked alone, and a task for each section of the design would be too much for one session to carry and for one review to check. So the unit is what has a check of its own.

- **A sub-task is one unit that has a check of its own:** one new module, or one change of an existing module, with its tests, in one part of the system: the device's backend, the host scripts and recipes, an image, the device's web UI, the HMI, the Portal's backend, its frontend, its infrastructure, the Staging_Tool, a document, one build, or one device.
- **It ends in one commit** on the stage's work branch that leaves every suite of the stage green, with the baselines that the change makes stale in the same commit. A task on a device ends in its entry of the record.
- **Its check is one command, or a short list of commands, with the result that passes.** For a task on a device it is the named observations in the record.
- **A module that the design describes at length is cut along the design's own parts:** the manager in eight sub-tasks, the Engine_Supervisor in two, the Adapter in two for stage 2 and two more for stage 5, calibration in four after the file's writer of stage 2, and the round of a stage in one sub-task for each build with its device.
- **A top-level task is one component of a stage.** A review can sign it off when its sub-tasks are ticked.

The list has 192 sub-tasks in 45 tasks: 4 before stage 1, 32 in stage 1, 57 in stage 2, 20 in stage 3, 31 in stage 4, 19 in stage 5, 20 in stage 6 and 9 after stage 6.

### What a stage delivers by itself

With the branches above nothing reaches `main` before the end, so nothing half-built can lie on `main`. The rules below add that the integration branch is whole after every stage: if the work stops after stage n, the branch holds stages 1 to n, each of use by itself or inert, and the owner can decide what becomes of it. The switches are the design's own lists and probes, because a flag of the feature's own would be a rule that neither document asks for.

- **An allow-list is the switch of a later stage.** The Tasks and the keys of a request (stage 2: `detect` and `caption`; stage 5: the other three, with the settings of a line), the parameters of the node (stages 4, 5 and 6), and the list of calling stations (stage 6). What is not on the list yet is refused with the answer that the design gives a value that is not allowed.
- **No route, page, parameter or document of a later stage comes earlier.**
- **What a stage brings for a later one is inert and says so:** the Engine_Environment in the images of stage 1, which nothing starts before stage 2.
- **The Model is offered nowhere by the code alone.** The Offered_Targets are the keys of a map that is empty where a Portal's owner has not set it (DD26).
- **Each stage brings the tests, the baselines and the documents of what it delivers,** so that no document describes what is not there.

What each stage delivers by itself, and what "done" means for it, stands at the head of the stage.

### What needs the owner's word

A task that needs the owner's word carries the mark `**(owner's word)**` at the end of its title, and its first bullet, `Owner's word for:`, names what the word is for. It starts only after the word. The mark has one form, so that one search finds every such task: 64 of the 192 sub-tasks carry it. How the word is given, for each task or once for a stage's round, is open decision P3. The list is written so that either works: every marked task says what it does, on which kind of device or in which kind of account, and what it leaves behind.

| Kind | What it covers in this list |
| --- | --- |
| A deployment to a device | A LocalServer, a Model_Component, a change of a deployment's configuration, and a device put back on the version that it ran before |
| A change in an AWS account | A Portal deploy; a build on the Build Fleet, which publishes a component; staging into the model bucket; a component made by hand; the map of floors; a client at the authorization server |
| A change of a host setting | The first deployment of stage 1's LocalServer to a JetPack 6 device, which installs the Railgate_Unit; the Railgating switch written by hand for step 12 of the Feature_Validation; a form of Sign_In switched on; a reboot; a power cut |
| Root on a device | Reads and commands as root, `sysrq`, a command inside the Engine_Container, the Station_Client_File |
| A temporary user | A local account for a form of Sign_In, a station's client at the authorization server, a Portal account for a role |
| A merge into `main` | Task 45.2 |
| The owner's or an admin's own act | Staging with their own Hugging Face account (D24); recording the review of the Model's code under their own Portal account (D36) |
| A read on a device | Any contact with a device, also one that changes nothing |

### What the owner has to bring

What no task can make, with the stage that first needs each:

| What | First needed |
| --- | --- |
| The word to start, and the answers to the open decisions of the plan, or the word that the recommendations hold | Task 1.1 |
| A JetPack 6 device and a JetPack 7 device, online and with a route to each, registered with the validating Portal, with DDA's vision models loaded and a workflow that infers at the line's rate, an image source, and room on the disk for the larger image and for the Model's files (DD13: 12.5 GB and 2 GiB more while a download runs) | Stage 1; the Model from stage 2 |
| On the JetPack 6 device: whether the station uses the CSI camera and a system suspend, so that the order of the Railgate_Unit and the suspend can be checked there | Stage 1 |
| For both: a way to cut the power or the word for `sysrq` as root, and times at which a reboot may stop the line. A reboot that ends a Standstill takes about twelve minutes | Stage 1 |
| A device of each of the five other architectures, online and with a route: JetPack 5, generic arm64, amd64, amd64 with NVIDIA, arm64 with NVIDIA, each with the models, workflows and forms of Sign_In that it runs today | Stage 1 |
| The validating Portal: the one Portal that runs the Feature_Validation (D37), which is no production Portal, with its Build Fleet, a use case that holds the devices above, and the right to deploy it from the feature's branch (open decision P4) | Stage 1 |
| Build servers: a dedicated server of each kind keeps the image layers between builds; with ephemeral compute every build is a full build. The cost of either is the owner's | Stage 1 |
| An arm64 machine with Docker for the generic ARM64 build, which the Build Fleet does not offer, with the right to publish from it | Stage 1 |
| The pip reports that the two Bundle_Validations kept (S10, S12), from which the locks take their hashes. They are outside the repository | Task 3.1 |
| A Hugging Face account that has accepted the gate's terms of the Bundle, used by its holder on a machine of their own, with AWS credentials for the use case's model bucket (D23, D24); and the three commits of the Model_Revision to stage | Stage 2 |
| The review of the Bundle's code at that revision, and the account that records it (D21, D36; open decision P7) | Before task 23.4 |
| A second host for the calls of stage 6. The two target devices can call each other, so what is needed is a route between them on the TLS port, and a host of any other kind for a call of the API with a client of its own | Stage 6 |
| The authorization server behind the devices' token authentication, with the right to make and to withdraw a client for a station; and both forms of Sign_In configured on the two target devices | Stage 4 for the node with Sign_In on; stage 6 |
| Pictures of the owner's own parts, at least 20 clean and 20 defective for each camera that is to be calibrated (D22, Req 22.7). Without them the calibration of the Feature_Validation runs on the repository's cookie pictures (45 clean and 40 defective), which shows the way and says nothing of the owner's parts | Stage 4 |
| The owner's word where a measurement brings a decision back: a Task that is slower without transparent huge pages (after OD12), a security gate that fails on a pinned package, a mount whose device and inode differ (§2, way (b)), a fit on JetPack 7 that is not shown | When it comes up |

What the owner does outside the list: the report to NVIDIA and the questions to the Model's authors (D27, D28). The list waits for no answer.

### Check commands

The tasks name their checks by these names. A command runs from the root of the repository unless a directory is named.

| Name | Command | Source |
| --- | --- | --- |
| `RAINIER_SUITES` | `python -m pytest --noconftest -p no:cacheprovider -v test/backend-test/rainier_runtime`, with `PYTHONPATH=src/backend:test/backend-test`, in an environment that holds the packages of `.github/build-gate-suites/requirements-test-venv.txt` | The new step of the required check (design, "Where the suites run") |
| `DEVICE_PYTEST <paths>` | `python3 -m pytest <paths> -q -p no:cacheprovider` | Design, "Testing" |
| `BUILD_RULE_SUITES` | `python3 -m pytest test/backend-test/build_save_pkgs -p no:cacheprovider --noconftest -q` | `builds.md` |
| `GUARD_SUITE` | The two files of `builds.md`, "Before dispatching any build", step 5 | `builds.md` |
| `PRESERVATION` | The command of `builds.md`, "Security preservation gate", step 3, in the backend image | `builds.md` |
| `DOCKERFILE_BASELINES` | The masked-bytes test of `builds.md` and `python3 -m pytest test/backend-test/backend_jammy_pkgs -p no:cacheprovider --noconftest -q` | `builds.md` |
| `WEBUI_JEST` | `(cd src/frontend && npm ci --ignore-scripts --no-audit)`, then `python3 .github/scripts/run_device_web_ui_tests.py` | `.github/workflows/device-web-ui-tests.yml` |
| `HMI_VITEST` | In `hmi`: `npm test` | `hmi/package.json` |
| `PORTAL_PYTEST <file>` | In `edge-cv-portal/backend`, in the Portal's test environment: `python -m pytest tests/<file> -q -p no:cacheprovider`, one file for each process | Design, "Testing"; the repository's other task lists |
| `LAYER_PYTEST` | In `edge-cv-portal/backend/layers/workflow_core`: `python -m pytest tests -q -p no:cacheprovider` | The repository's other task lists |
| `MIRROR` | `DEVICE_PYTEST test/backend-test/workflow_engine/test_vendored_catalog_mirror.py` | Design, §6 |
| `PORTAL_VITEST <files>` | In `edge-cv-portal/frontend`: `npx vitest run <files>` and `npx tsc --noEmit -p tsconfig.json` | The repository's other task lists |
| `CDK_TEST` | In `edge-cv-portal/infrastructure`: `npm run build && npx jest` | The repository's other task lists |
| `HARNESS_SELFTEST` | `python3 -m pytest test/on-hardware/harness/selftest -q -p no:cacheprovider` | The harness README |
| `TRACKED_CREDENTIALS` | `python3 .github/scripts/check_tracked_credentials.py "$(git write-tree)"` before each commit, and the loop of `builds.md` over the commits that a push adds | `builds.md` |

## Tasks

### Before stage 1: the start

The group makes the work ready to start: the owner's word, the branches, the base read again, and the file of the record. It writes no code of the feature.

- [ ] 1. The start
  - [ ] 1.1 The owner's word to start **(owner's word)**
    - Owner's word for: the start of the implementation.
    - Record the owner's answers to the open decisions of the plan, or the word that the recommendations hold, under "Open decisions of the plan", in the form in which `design.md` records the decisions on OD1 to OD14: the owner's words and how they are read.
    - Where an answer takes another way than the recommendation, write the tasks that the decision names anew before the work starts.
    - Confirm with the owner each row of "What the owner has to bring" that stage 1 needs.
    - Design: DD28; "The owner's decisions on OD1 to OD14".
    - Check: the section holds an answer or the recommendation for each of P1 to P8, and every row of "What the owner has to bring" that stage 1 needs is confirmed.
    - _Requirements: none (it carries out the owner's decision that implementation starts only on the owner's word)_
  - [ ] 1.2 The branches and the base
    - Take `main` into the spec branch by a merge if it has moved. The commit of `main` that the spec branch then holds is the base of the work.
    - Cut `feat/rainier-vl-engine` from the base and `feat/rainier-vl-engine-stage1` from it, and push both without force.
    - Design: DD28; DD23 (no part of the feature on `main` before the merge).
    - Check: the tree of the integration branch equals the base, and the base's 40 characters go on record at the head of the file of task 1.4.
    - _Requirements: 1.4_
  - [ ] 1.3 The base read again
    - Read every file that the design cites at the base, and list what moved since `4e268624`, the commit that the design read, with what each change means for the task that touches the file. The list goes on record with the base.
    - Establish whether the llama.cpp engine work that plans to change the same catalog and Portal files has reached `main`.
    - Put a correction into the task concerned. Take a choice of the design that no longer fits to the owner.
    - Design: the design's Overview (the commit that it reads); DD22, DD26 (additive beside the other engines).
    - Check: each path that `design.md` cites resolves at the base or is one that the design adds, and each file that changed since `4e268624` is on the list.
    - _Requirements: 1.4, 13.9, 16.8_
  - [ ] 1.4 The record's file
    - Make `.kiro/specs/rainier-vl-engine-support/verification-notes.md` on the spec branch with its frame: at its head the base and the list of task 1.3, and for each stage the candidate commit, each build by variant and commit, each device check by kind of device and versions of its software, what was exercised with its figures, what was not verified, and what the round settled.
    - State the rules of a record at its head: a device by its kind, a build by its variant and its commit, and no route, login, account, name of a device or line of a raw output (Overview, "What a record and a pull request say").
    - Design: "Testing" (the Feature_Validation's records; "What the repository's rules ask of a change that runs on a device").
    - Check: the file holds the frame and no entry of a stage, and `TRACKED_CREDENTIALS` passes.
    - _Requirements: 2.2, 22.8_

### Stage 1: the images, the Railgate_Unit and the GPU_Power_Watch

**DD28:** "the images of both targets with the Engine_Environment and their checks, the Railgate_Unit and the GPU_Power_Watch".

**What the stage delivers by itself.** On a JetPack 6 station Railgating is off from every boot on, before Docker starts. On a station of either target the LocalServer sees a Standstill and says so on every surface that DD19 names: the feature-config list with its start and stop answers, the shadow and the GPU-status route, the list and the 503 of the Text_Generation_API, `GET /system/gpu-power`, the banner of the web UI and the alert of the Portal's device page. Both serve the vision models and the vLLM models, with or without the Model (Req 19.1). The images of JP6, JP7 and ARM64_NVIDIA carry the Engine_Environment, 2.7 and 2.9 GB, which nothing starts before stage 2. The devices of the other targets behave as today; their web UI gets one 404 for each load of the application. If the work stops here, the owner decides whether the images keep the layer or the default of `RAINIER_ENGINE` becomes 0, which is a change of two Dockerfiles with their baselines.

**Done when.**

1. Tasks 2 to 8 are ticked, each with its check.
2. The gate of task 8.1 holds at the candidate commit.
3. The Build Fleet built the JP6 and the JP7 image with the Engine's layer: every check of DD5 to DD8 passed, the venv holds what its list names, and the build's security gates passed with none overridden (Req 21.5). The growth of each image and of its build time is on record (Req 5.2).
4. On a JetPack 6 device: after a reboot and after a LocalServer deployment the switch reads `0` before Docker starts, the journal shows the unit done before Docker and, with the CSI camera, before the two camera units, and `GET /system/gpu-power` and the shadow read as DD19 says outside a Standstill.
5. On a JetPack 7 device: the watch reads the status of the GPU's PCI device, and no unit is installed.
6. On both: DDA's vision models infer as before, and the backend is healthy for the time of open decision P8.
7. A device of each of the five other architectures ran the stage's built and deployed LocalServer with the check of OD11.
8. The record is written, the documents of stage 1 are in, and the stage changed nothing under `src/backend/alembic/`.
9. The work branch is merged into the integration branch with its statement.

- [ ] 2. The package and the probes
  - [ ] 2.1 The package in every backend image
    - Add `src/backend/rainier_runtime/__init__.py`, which imports no submodule, so that each module of the package can be imported alone.
    - Add `COPY rainier_runtime ./rainier_runtime` to the five backend Dockerfiles, `src/backend/Dockerfile`, `Dockerfile.jp5`, `Dockerfile.jp6`, `Dockerfile.jp7` and `Dockerfile.x86_64_nvidia`, beside the copy of `llamacpp_runtime`. Nothing imports the package on an image yet.
    - Update the baselines of the five Dockerfiles in the same commit, as `builds.md` words it for each ("Pinned Python packages", the rule on an edit of a backend Dockerfile), and name them in the commit.
    - Design: §3 "Every backend Dockerfile", "What changes with the images".
    - Check: `DEVICE_PYTEST test/backend-test/stream_ingest/test_backend_image_package_coverage.py`, `DOCKERFILE_BASELINES`, `GUARD_SUITE` and `PRESERVATION` pass.
    - _Requirements: 20.1, 21.2_
  - [ ] 2.2 The two probes
    - In `src/backend/utils/text_generation_engines.py`, with the standard library alone: the constant `RAINIER_ENGINE_ENV_RECORD`, `/opt/dda/rainier/ENGINE_ENV.json`, which is the one definition of the Engine_Environment_Record's path; `rainier_target(environ)`, the value of `DDA_RAINIER_TARGET` when it is `arm64_jp6` or `arm64_jp7` and None otherwise; and `rainier_engine_available(exists, environ)`, true where the file at that path exists and is a JSON object whose `target` is a string equal to `rainier_target(environ)`.
    - Where `rainier_target(environ)` is None, `rainier_engine_available` gives false without asking `exists` or reading a file. It raises nothing: an exception of `exists`, of the read or of the parse gives false, because `app.py` calls it at import, where no `try` contains an exception.
    - Design: §1 "`utils/text_generation_engines.py`"; "Testing" (the two probes).
    - Check: `RAINIER_SUITES` pass with new cases in `test/backend-test/rainier_runtime/`, in the shape of `test/backend-test/llamacpp_runtime/test_property_engine_probe.py`: `rainier_target` for an absent, an empty, each target's and another value of `DDA_RAINIER_TARGET`; `rainier_engine_available` for each of them with a record that is absent, names that target, names the other target, does not parse, is a JSON array, is `null`, has a `target` that is a number, or has a directory standing at its path; an `exists` that raises, which gives false; and an `exists` that fails the test when it is called where the target is None.
    - _Requirements: 20.1, 20.3_
- [ ] 3. The inputs of the Engine_Environment
  - [ ] 3.1 The locks and the lists
    - Add `src/backend/rainier_engine_env/jp6/` and `src/backend/rainier_engine_env/jp7/`, each with `engine-native.lock`, the four wheels of the Jetson_Index that DD5 names, and `engine-pypi.lock`, the wheels from PyPI, pip among them and on JetPack 6 `setuptools`. Each line is `name==version --hash=sha256:...`. The locks hold neither `kernels` nor a package of the OCR add-ons, and they hold `sentencepiece` and `protobuf`.
    - Take names, versions and hashes from the pip reports that the two Bundle_Validations kept (S10, S12), which the owner brings. Copy no line of a report. If an index no longer serves a wheel with its locked hash, the build fails at that step and the lock changes in one commit with its records. For `mamba_ssm` stop instead and take the point to the owner, by a reading that the Notes name: the patch of DD6 was shown on that build alone.
    - Add `src/backend/pip_constraints/jp6/requirements-rainier-engine-py310.txt` and `src/backend/pip_constraints/jp7/requirements-rainier-engine-py312.txt`, which list what the finished venv holds, one `name==version` a line, and write the records `src_backend_pip_constraints_jp6.sha256.txt` and `src_backend_pip_constraints_jp7.sha256.txt` anew. Add a test to `test/backend-test/build_save_pkgs` that holds the names and versions of each lock equal to its list.
    - In the same commit: the two bullets of `builds.md`, "Pinned Python packages", that name the lists of `jp6/` and `jp7/`, and the two rows of the table of the README's section 4.8.
    - Design: DD5; §3 "What changes with the images"; "Error handling" (the image build); "Security" (what is pinned); "Testing" (tests of the build rules).
    - Check: `BUILD_RULE_SUITES` pass, the new parity test among them, and each list names `sentencepiece` and `protobuf` and no `kernels`.
    - _Requirements: 5.3, 5.4, 5.5, 5.10, 6.1, 6.3, 7.4, 17.2, 21.2, 21.3_
  - [ ] 3.2 The copy of upstream's `generation.py`
    - Add `src/backend/rainier_engine_env/patches/mamba_ssm/utils/generation.py.v2.3.0`, the file `mamba_ssm/utils/generation.py` of `state-spaces/mamba` at the tag and the commit that DD6 names. The name does not end in `.py`, so the directory is no backend package for the rule of `builds.md`.
    - Add the attribution of the file, which is under the Apache License 2.0, to the repository's `NOTICE`.
    - Add a test to `test/backend-test/build_save_pkgs` that holds the copy to the size and the SHA-256 that DD6 gives for it, and that finds no file of `src/backend/rainier_engine_env/` whose name ends in `.py`.
    - Design: DD6; "Error handling" (the image build); "Security" (what is pinned).
    - Check: `BUILD_RULE_SUITES` pass with the new test, and the package coverage test of task 2.1 still passes.
    - _Requirements: 1.8, 6.7, 6.8, 7.8, 7.9, 17.6_
  - [ ] 3.3 The locks of the NVIDIA packages
    - Add `nvidia-debs.lock` to `src/backend/rainier_engine_env/jp6/` and to `src/backend/rainier_engine_env/jp7/`, with the URL on NVIDIA's package server and the SHA-256 of each package of DD8: the cuDSS package on JetPack 6, and the cuDSS package and the two NVPL packages on JetPack 7, each by the name and at the version that DD8 gives. The SHA-256 is the one that NVIDIA's signed index gives for that version.
    - Read the directories that hold the libraries from each package, and note them for task 3.4. The design could not settle them: the build writes them into the Engine_Environment_Record.
    - Add a test to `test/backend-test/build_save_pkgs` that holds each line of the two locks to its form.
    - Design: DD8; "Error handling" (the image build); "Security" (what is pinned); "What the design could not settle, and why" (the directories inside NVIDIA's packages).
    - Check: `BUILD_RULE_SUITES` pass with the new test, and a download of each package equals its locked SHA-256.
    - _Requirements: 5.1, 6.2, 7.2, 17.7_
  - [ ] 3.4 The build's check and the record
    - Add `src/backend/rainier_runtime/engine_env_check.py`, which runs under the venv's interpreter without a GPU and fails on each condition of DD7: `pip check` finds a broken requirement; `import mamba_ssm` or `import causal_conv1d` fails; the two prefill functions of `mamba_ssm` or the functions of `causal_conv1d` that the fast path of the pinned `transformers` takes do not import; the warning by which `transformers` says that the fast path is not available is not in that module's source; `import torch` fails with the venv's library path; or `libcuda.so.1` resolves to the `compat` folder of the image's CUDA toolkit.
    - The script also writes the Engine_Environment_Record with the fields of "Data contracts" and no time, so that the same inputs give the same id. It imports the venv's packages only inside the functions of its checks, and it carries its own copy of the record's path, because it runs where the backend's packages are not.
    - Read the names of the two prefill functions and of the convolution functions, and the text of the warning, from the pinned wheels when the check is written. The design could not settle them, and the rule of DD7 does not depend on them.
    - Design: DD7; §1 `engine_env_check.py`; "Data contracts" (the Engine_Environment_Record); "Error handling" (the image build); "What the design could not settle, and why" (the exact names in the pinned wheels).
    - Check: `RAINIER_SUITES` pass: with stand-ins for the venv's packages each failure of DD7 fails the check by its name; the same inputs give the same bytes of the record; and the script's copy of the path equals the constant of task 2.2.
    - _Requirements: 2.2, 5.6, 6.5, 6.7, 7.2, 7.6, 7.8_
- [ ] 4. The image layers
  - [ ] 4.1 The layer of `src/backend/Dockerfile.jp6`
    - Add the layer under `ARG RAINIER_ENGINE=1`, after the vLLM layer and before the copy of the backend's code, in the five steps of §3: `python3.10 -m venv /opt/dda/rainier/venv` and the two pip steps of DD5, the native lock from the Jetson_Index of the target with the venv's own pip and then the PyPI lock, each with `--no-deps --require-hashes --only-binary :all:` and one index; the patch of DD6, with both checksums and the removal of what was compiled from the old file; the NVIDIA package of DD8, checked against its lock and unpacked with `dpkg-deb -x` into `/opt/dda/rainier/nvidia/` between the image's snapshot calls; the links of `cuda.h` of DD10; and `engine_env_check.py` of DD7, which writes the record.
    - Every pip command of the venv carries `PIP_CONSTRAINT=/pip_constraints/jp6/requirements-rainier-engine-py310.txt`, `SSL_CERT_FILE` and `PIP_CERT` on the command, and no command sees both indexes. The layer copies only its inputs to `/opt/dda/rainier/build/` and removes that directory at its end. With `RAINIER_ENGINE=0` the layer is skipped and the image is the image of today.
    - The image's last check step gains the second run of `check_pip_constraints.py`, under the venv's interpreter and against the venv's list, when the layer ran. `test/backend-test/build_save_pkgs/_pip_constraints_support.py` takes `/opt/dda/rainier/venv/bin/` as an interpreter of its own whose commands name its list, as it takes the MCP venv today.
    - In the same commit: the masked copy and the sha256 baseline of the Dockerfile; in `builds.md`, "Pinned Python packages", the rule on pip commands for a command of the Engine venv and the rule on `check_pip_constraints.py` for its second run; and in the README's section 4.8 the paragraph on the Engine venv beside the one on the MCP server's virtualenv.
    - Design: DD4; DD5; DD6; DD8; DD9; DD10; §3 "`src/backend/Dockerfile.jp6`", "What changes with the images"; "Error handling" (the image build); "Testing" (tests of the build rules).
    - Check: `BUILD_RULE_SUITES` and `DOCKERFILE_BASELINES` pass, with the venv as an interpreter of its own in `test_pip_constraints_jp6.py`, and with `test_build_context_ignore.py`, which holds because `src/backend/.dockerignore` covers the new directories already. The build of the image is task 8.3.
    - _Requirements: 5.1, 5.2, 5.3, 5.7, 5.11, 6.1, 6.2, 6.4, 6.6, 6.7, 6.8, 21.2, 21.3, 21.4_
  - [ ] 4.2 The layer of `src/backend/Dockerfile.jp7`
    - Add the apt step that installs `python3.12-venv` and `libpython3.12-dev`, between the image's snapshot calls. `src/backend/apt_snapshot/jp7/dpkg-packages.list` gets the two packages and the versions that the snapshot gives the packages that they upgrade; the timestamps stay, and the record `src_backend_apt_snapshot_jp7.sha256.txt` is written anew in the same commit.
    - Read the lines that the apt step adds to the list from the step's own output, in a container of the base image with the snapshot's sources. The design could not settle them: the snapshot decides them. Where that cannot be done, the first JP7 build ends at `check_dpkg_packages.py` and prints them (task 8.5).
    - Add the layer of task 4.1 with the inputs of `jp7/` and these differences: the venv is built from `/usr/bin/python3.12`; the native lock comes from the Jetson_Index of JetPack 7; the NVIDIA packages are the three of DD8; `cuda.h` comes from the image's CUDA 13.0 toolkit, whose assembler the record names; and the list is `requirements-rainier-engine-py312.txt`. Update the Dockerfile's baselines in the same commit.
    - The image of ARM64_NVIDIA, which this Dockerfile builds as well, gets the layer too and does not use it: `builds.md` forbids a step that installs a package for one of the two images alone, and the owner has decided that this image carries the layer until `arm64_nvidia` gets lists of its own (OD5).
    - Design: DD4; DD5; DD6; DD8; DD9; DD10; OD5; §3 "`src/backend/Dockerfile.jp7`", "What changes with the images"; "Error handling" (the image build); "Testing" (tests of the build rules); "What the design could not settle, and why" (the lines that the JetPack 7 apt step adds).
    - Check: `BUILD_RULE_SUITES` and `DOCKERFILE_BASELINES` pass, `test_apt_snapshot.py` and `test_pip_constraints_variants.py` among them. The builds of the two images are tasks 8.5 and 8.11.
    - _Requirements: 5.1, 5.2, 5.3, 5.7, 5.11, 7.1, 7.2, 7.3, 7.7, 7.8, 7.9, 20.4, 21.2_
- [ ] 5. The Railgate_Unit
  - [ ] 5.1 The unit, its script and its installer
    - Add `src/host_scripts/dda_gpu_railgate.sh`. It finds the GPU's device directory through `/sys/class/devfreq/*/device/of_node/name`, as the Load_Watchdog finds it, waits at most 60 s for `railgate_enable` to appear, writes `0` under `timeout 5`, reads back `railgate_enable` and `power/autosuspend_delay_ms`, and logs the result to the journal. It checks at each boot that the LocalServer's artifacts are still on the device, and when they are gone it disables the unit and writes nothing. It exits 0 when it wrote and read back `0`, 2 when the directory or the switch did not appear, 3 when the write did not end, 4 when the read back is not `0`, and 5 when the component is gone.
    - Add `src/host_scripts/dda-gpu-railgate.service`: `Type=oneshot` with `RemainAfterExit=yes`, `WantedBy=multi-user.target`, `Before=docker.service nvidia-csi-capture.service nvargus-daemon.service`, and an `ExecStart=` that names `/usr/local/lib/dda/dda_gpu_railgate.sh`.
    - Add `src/host_scripts/install_gpu_railgate_service.sh`. It makes `/usr/local/lib/dda/` a directory of root with mode 0755, installs the script there with `install -o root -g root -m 0755` and the env file `dda-gpu-railgate.env`, which holds the directory of the component's unarchived artifacts without its version, with mode 0644, copies the unit to `/etc/systemd/system/`, runs `systemctl daemon-reload` and `systemctl enable dda-gpu-railgate.service`, then `systemctl start dda-gpu-railgate.service || true`, and writes the unit's status to its output. It exits non-zero only when a copy, the reload or the enable fails, so a unit that runs and fails does not fail the LocalServer's deployment.
    - Design: DD18; §4 "The Railgate_Unit"; "Error handling" (Loads, the three rows of the host; the GPU_Power_Watch and the host); "Validation of external inputs" (`railgate_enable`); "Invariants" (what root runs on the host, root alone can write); "Security" (what root runs on the host); "Testing" (tests of the build rules).
    - Check: `DEVICE_PYTEST test/backend-test/host_scripts/test_gpu_railgate_service.py` (new) passes with the cases that "Tests of the build rules" names: the script against a fake sysfs, with the write, the read back, a write that does not end, a switch that does not appear and a component that is gone; the installer against a fake `systemctl` and a stand-in of `install` that records its calls, both on the `PATH`, where a unit that exits 2 leaves the installer at exit code 0 with the status in its output, a failed copy or enable makes it exit non-zero, and the calls of `install` name the owner and the group `root`, the mode 0755 for `/usr/local/lib/dda` and for the script, and the mode 0644 for the env file; and the unit file's `ExecStart=` and the `Before=` line of its `[Unit]` section.
    - _Requirements: 19.1, 19.2, 19.12_
  - [ ] 5.2 The Install step of the JetPack 6 recipe
    - In `recipe-arm64-jp6.yaml`, the last line of the Install step, which runs `install_nvidia_csi_service.sh` today, runs the CSI installer and then `install_gpu_railgate_service.sh`, joined by `&&`, with the directory of today's line. The step's script runs its lines without `set -e`, so its exit code is that of its last line: the step fails when either script fails, and the railgate installer does not run after a CSI installer that failed. The prep script's installer joins the line in task 14.4.
    - Update the recipe's preservation baseline in the same commit, and say in the commit which hash was written anew and why.
    - No other recipe gets the unit: JetPack 5 devices get none (D19), and the Install step of `recipe-arm64-jp7.yaml` stays as it is in this stage.
    - Design: §4 "`recipe-arm64-jp6.yaml`"; DD18; "Testing" (tests of the build rules).
    - Check: `DEVICE_PYTEST test/backend-test/deploy_reliability/test_rainier_recipe_steps.py` (new) passes: the line's order, and with stand-in scripts an installer that exits 1 fails the step and the one behind it does not run. `PRESERVATION` passes.
    - _Requirements: 19.2, 19.10, 21.2_
- [ ] 6. The GPU_Power_Watch and what shows a Standstill
  - [ ] 6.1 The watch **(owner's word)**
    - Owner's word for: one read on a JetPack 7 device, without root and without a change, of the path of `power/runtime_status` under the GPU's PCI device, which no source names.
    - Add `src/backend/dda_triton/gpu_power_watch.py` with `GpuPowerWatch`: one daemon thread that reads the GPU_Power_Status once a second. On JetPack 6 it finds the GPU's device directory by `/sys/class/devfreq/*/device/of_node/name` against the Load_Watchdog's `GPU_NODE_NAMES` and reads the Railgating switch back every 20 s. On JetPack 7 it reads the status of the GPU's PCI device and no switch. It imports `GPU_NODE_NAMES` and `GPU_POWER_TRANSITIONS` of the Load_Watchdog and no other part of it, and it never opens the `load` file, runs `tegrastats` or calls into the GPU.
    - Five reads in a row of `suspending` or `resuming` start a Standstill with the time of the first, and a read of another status ends it. The class offers `reading()`, `standstill()`, `reason()` with the text of DD19, which tells the operator to reboot, `read_railgating()`, `needs_gpu(record)`, which is false only for an Active_Provider_Record that reads `gpuActive: false`, and `overlay_statuses(statuses, records)`.
    - A status file that cannot be read gives `unknown` and no Standstill, logged at INFO once. A switch that cannot be read gives `railgating: unknown`, logged at WARNING once. Where the read on the device finds no path, the watch reports `unknown` on JetPack 7 and no Standstill.
    - Design: DD19; OD9; §1 "`dda_triton/gpu_power_watch.py`"; "Validation of external inputs" (`railgate_enable`, `power/runtime_status`); "Error handling" (the GPU_Power_Watch and the host); "What the design could not settle, and why" (the path of the JetPack 7 GPU's status).
    - Check: `RAINIER_SUITES` pass with the cases of the watch against a fake sysfs: five reads, the status words, `unknown`, `read_railgating()`, which reads at once and becomes the last reading, `needs_gpu` for a record that reads `gpuActive: false`, one that reads `true` and none, `overlay_statuses` in a Standstill and out of one, and a `load` file that fails the test when it is opened.
    - _Requirements: 11.3, 19.1, 19.6, 19.8, 19.9, 19.12, 19.13_
  - [ ] 6.2 The start of the watch and its route
    - In `src/backend/app.py`, at import beside `VLLM_AVAILABLE` and `LLAMACPP_AVAILABLE`: `RAINIER_TARGET = text_generation_engines.rainier_target(os.environ)`. `start_gpu_power_watch()` runs before the runtimes where `RAINIER_TARGET` is not None: it starts the GPU_Power_Watch, installs it with `gpu_power.set_watch`, and returns it. A failure there is contained and logged at ERROR with `[GPU POWER WATCH STARTUP FAILED]`, after which it installs nothing and returns None. The three other setters of the design join with tasks 6.3 to 6.5, each with its module.
    - Add `src/backend/endpoints/gpu_power.py`, a router from `get_api_router()` with the one route `GET /system/gpu-power`, which answers `{runtime_status, standstill_since, railgating}`. Until `set_watch(watch)` has given it the watch, it answers `unknown` for the status and for the switch and null for the time. `app.py` imports and includes it only where `RAINIER_TARGET` is not None, so every other image keeps its set of routes and answers 404 on the path.
    - The backend service's environment in `src/docker-compose.yaml` gains `DDA_RAINIER_TARGET`, written `${DDA_RAINIER_TARGET:-}`, so that every other recipe gets an empty value without a warning of Compose. The Startup step's `SetEnv` gains `DDA_RAINIER_TARGET: "arm64_jp6"` in `recipe-arm64-jp6.yaml` and `DDA_RAINIER_TARGET: "arm64_jp7"` in `recipe-arm64-jp7.yaml`. The preservation baselines of the three files change in the same commit.
    - Design: DD19; §1 "Wiring in `app.py`"; §5 "`endpoints/gpu_power.py`"; §4 (the recipes of the two targets).
    - Check: `RAINIER_SUITES` pass with `test_app_wiring.py` (new), in the shape of `test/backend-test/llamacpp_runtime/test_app_wiring.py`: the probe statement of `RAINIER_TARGET`; the router of `endpoints/gpu_power.py` included under `RAINIER_TARGET` alone; no `GET /system/gpu-power` registered without `DDA_RAINIER_TARGET`; and `start_gpu_power_watch()`, which installs the watch and returns it, and after a failure installs nothing and returns None. `PRESERVATION` passes.
    - _Requirements: 19.11, 20.1, 20.3, 21.2_
  - [ ] 6.3 The report path of the Load_Watchdog
    - In `src/backend/dda_triton/load_watchdog.py`: `set_gpu_power_watch(watch)`, None by default, with which `start_gpu_power_watch()` of task 6.2 installs the watch.
    - `build_model_status_snapshot`, right after it reads each model's Active_Provider_Record and before `device_gpu_status` and `readiness_parts` run, takes the watch's `overlay_statuses(statuses, records)` in place of `statuses` and adds the key `gpuStandstill`: `{"since", "runtimeStatus"}` during a Standstill, and `null` outside one. Where no watch is installed, the document is today's and has no such key.
    - `_maybe_report(statuses, now)` asks the watch for `standstill()` first. During a Standstill it reads the records of its statuses and takes `overlay_statuses` before `readiness_parts`, and where a watch is installed it puts `gpuStandstill` into the signature that decides whether a report is due. The watchdog's observation, its decisions, its self-heal and its hold still take Triton's own statuses.
    - Design: DD19; §1 "`dda_triton/load_watchdog.py`"; "Invariants" (during a Standstill no model that needs the GPU is reported usable or served).
    - Check: a new suite beside those of `test/backend-test/triton_cleanup_wedge/` passes with the cases of the report path: with a fake watch in a Standstill, the list route, the GPU-status route and a watchdog tick hand the reporter the same overlaid statuses and `gpuStandstill`; with a watch and no Standstill the key is `null`; a Standstill that starts while Triton's statuses stay `READY` makes the watchdog's report due, and so does its end, while the watchdog's decisions take Triton's own statuses. The four suites that build these documents today, `test_self_heal_surfaces.py`, `test_exploration_wedge_report.py` and `test_load_watchdog_detection.py` of that directory and `test_fixcheck_gpu_status_endpoint.py` of `test/backend-test/model_gpu_fallback_visibility/`, install no watch and pass unchanged. The case of `test_app_wiring.py` for this setter passes.
    - _Requirements: 11.3, 19.6, 19.11, 20.1, 20.2_
  - [ ] 6.4 The feature-config list
    - In `src/backend/utils/feature_configs_utils.py`: `set_gpu_power_watch`, with which `start_gpu_power_watch()` of task 6.2 installs the watch; `standstill_overlay(entries)`; and `get_features_text_generation()`, which in this stage returns the entries of `get_features_vllm()` with the overlay applied. The Model's own entries join in task 13.5.
    - `standstill_overlay` returns the entries as they are while no watch is installed or the watch reports no Standstill. During one it returns, for each entry of a model that needs the GPU, a copy with the status `UNAVAILABLE` and a `failureReason` with the text of DD19. The rule fails closed: every `VllmModel` entry needs the GPU, and every `TritonModel` entry but one whose Active_Provider_Record reads `gpuActive: false`; an entry without a record needs it.
    - In the same module, `get_features_triton()` ends with `get_features_text_generation()` in place of `get_features_vllm()` and applies the overlay to its Triton entries. In `src/backend/endpoints/feature_config.py`, the branch of `list_feature_configs()` for an empty repository calls `get_features_text_generation()`, and the start and stop routes pass the one entry that each answers through the overlay.
    - Design: DD19; §1 "`utils/feature_configs_utils.py`"; "Invariants" (during a Standstill no model that needs the GPU is reported usable or served).
    - Check: the feature-config suites, `DEVICE_PYTEST test/backend-test/utils/test_feature_configs_utils.py test/backend-test/utils/test_feature_configs_vllm_merge.py test/backend-test/api-endpoints/test_feature_configuration_api.py`, pass with new cases: the overlay's rule with one entry of each kind, among them a `TritonModel` whose record reads `gpuActive: false`, one whose record reads `gpuActive: true` and one without a record; both branches of the list in a Standstill, with a Triton repository that holds a model and with an empty one; the start and stop answers in a Standstill; and with no watch every entry is today's. The case of `test_app_wiring.py` for this setter passes.
    - _Requirements: 11.3, 19.11, 20.1_
  - [ ] 6.5 The Text_Generation_API in a Standstill
    - In `src/backend/endpoints/text_generation.py`: `set_gpu_power_watch(watch)`, None by default, with which `start_gpu_power_watch()` of task 6.2 installs the watch where the text-generation router is registered.
    - The vLLM branch of `generate` and of `generate-stream` answers 503 `{"model_name", "reason"}` with the text of DD19 while an installed watch reports a Standstill, before a request reaches the runtime. During one the list route answers every entry as `{"model_name", "state": "unavailable", "reason"}`. Outside one, and where no watch is installed, both answer as today.
    - Design: DD19; DD20; §5 "`endpoints/text_generation.py`"; "Invariants" (during a Standstill no model that needs the GPU is reported usable or served).
    - Check: `DEVICE_PYTEST test/backend-test/text_generation` passes with new cases: a vLLM name on `generate` and on `generate-stream` while a fake watch reports a Standstill gets 503 with the text of DD19; the same name with no watch installed is served as before; and `GET /text-generation/models` in a Standstill and out of one. The 15 test files that override `get_runtime` install no watch and pass unchanged. The case of `test_app_wiring.py` for this setter passes.
    - _Requirements: 19.11, 20.1, 20.2_
  - [ ] 6.6 The banner of the device's web UI
    - In `src/frontend/src/config/Interface.tsx`: `APIList.gpuPower`. In `src/frontend/src/api/SystemHealthAPI.ts`: `getGpuPower()`, an axios GET of it beside `getSystemHealth()`. An answer of 404, which the backend of every other target gives, sets the module's flag `gpuPowerRouteAbsent` and returns null, and once the flag is set the function returns null without a request. A failure of another kind rejects and leaves the flag unset. `resetGpuPowerRouteAbsent()` sets the flag back, for the tests alone.
    - In `src/frontend/src/components/layout/Layout.tsx`: a banner among the notifications of every page, the application-health page among them, while `GET /system/gpu-power` reports a Standstill, with the text of DD19: the status, since when, and the reboot, which the operator triggers. The read is a `useQuery` with `retry: false` and `refetchInterval: 20000`, when the application opens and every 20 s after while the page is visible. A reading of null shows no banner.
    - Design: DD19; OD9; §7 (`components/layout/Layout.tsx`).
    - Check: `WEBUI_JEST` passes with the cases that "Testing" names: the layout's banner with a Standstill and without one; `getGpuPower()` with axios's `get` replaced, where a 200 gives the reading, a 404 gives null and every later call gives null without a request, and a failure of another kind rejects and leaves the next call to send a request; and, with the layout rendered under the application's `createQueryClient()`, an answer of 404 after which no request follows at the next ticks of the interval, at a focus of the window, at a return of the network, at a new mount of the layout or after a `queryClient.clear()`, and a failure of another kind, which is repeated at the next 20 s and not at once. Each case begins with the flag unset.
    - _Requirements: 19.8, 19.11, 20.1_
  - [ ] 6.7 The alert of the Portal's device page
    - In `edge-cv-portal/frontend/src/types/index.ts`: `DeviceModelStatus` gains the field `gpuStandstill`. In `edge-cv-portal/frontend/src/pages/DeviceDetail.tsx`: an alert while the device's reported `model_status` holds a `gpuStandstill` that is not null, with the power status, since when, that the station's models that need the GPU are unavailable, and that a reboot ends it.
    - The alert stands right above the "Deployed models" container and outside its condition, because that container renders only for a `model_status.models` that is not empty, and a device with no Triton model reports `models: {}` with `gpuStandstill` set. The Portal's backend does not change for it.
    - Design: DD19; §9 (`pages/DeviceDetail.tsx`, the alert).
    - Check: `PORTAL_VITEST src/pages/DeviceDetail.modelStatus.test.tsx` passes with the four cases of "Testing": a `model_status` that holds `models: {}` and `gpuStandstill`, which shows the alert and no panel of deployed models; one with a model and the key, which shows the alert above the panel; and the key `null` and the key absent, which show none.
    - _Requirements: 19.11_
- [ ] 7. Where the suites run, the harness, the documents
  - [ ] 7.1 The required check
    - In `.github/workflows/build-gate-suites.yml`: a new step "Rainier-VL runtime suites", in the shape of the step "llama.cpp runtime suites", which runs `test/backend-test/rainier_runtime` in the job's virtual environment with `PYTHONPATH` `src/backend:test/backend-test`.
    - The step "Backend unit tests that need no image" names the new files of stage 1 beside its own: `test/backend-test/host_scripts/test_gpu_railgate_service.py` and `test/backend-test/deploy_reliability/test_rainier_recipe_steps.py`.
    - Bring the comments that count the steps of the job's virtual environment up to date, and name the new suites in the workflow's header. The files of stage 2 join with task 14.5, and the line of numpy in `.github/build-gate-suites/requirements-test-venv.txt` comes with task 32.3.
    - Design: "Testing" ("Where the suites run").
    - Check: `RAINIER_SUITES` pass locally, and on the stage's pull request the job "Run the suites that need no image" is green.
    - _Requirements: 22.6_
  - [ ] 7.2 The harness and the validation guide, for stage 1
    - In `test/on-hardware/harness/harnesslib/config.py`: `KNOWN_ARCHITECTURES` gains `arm64_nvidia`, which it lacks today, and `x86_64_nvidia`, by a reading that the Notes name: the harness refuses a value that it does not know, and the record of the amd64 with NVIDIA device has to name its own architecture. The harness README and its self tests follow.
    - Add `test/on-hardware/rainier_vl_validation.md`, beside the two vLLM validation guides, with the rules of a record, the rule for a load that stands still, the steps of stage 1 on the two targets, and the section for the devices of the other architectures with the check of OD11. The guide takes a device's route and login from the operator's `devices.yaml` when the harness runs, and writes none.
    - Design: "Testing" (the Feature_Validation; "What the repository's rules ask of a change that runs on a device"); §12; OD11.
    - Check: `HARNESS_SELFTEST` passes, and the guide names a device by its kind alone.
    - _Requirements: 21.6, 22.3, 22.6, 22.8, 23.1_
  - [ ] 7.3 The documents of stage 1
    - In `docs/multi-runtime-inference.md`: the Standstill on JetPack 6; Railgating, which the Railgate_Unit switches off at every boot, with its cost of about 0.5 W at rest; how the LocalServer shows a Standstill, on the surfaces of DD19; and the reboot that ends it, which the operator triggers and which ends through the hardware watchdog after about twelve minutes.
    - The text of the reboot is the one that the LocalServer shows in its `failureReason` and in the banner.
    - Design: §12; DD18; DD19; OD9.
    - Check: each of the four things that Req 23.4 names is in the document, and the text of the reboot equals the one of the GPU_Power_Watch's `reason()`.
    - _Requirements: 19.8, 23.1, 23.4_
- [ ] 8. Stage 1 on devices
  - [ ] 8.1 The gate
    - Fix the candidate commit: the pushed head of `feat/rainier-vl-engine-stage1`, after `main` was taken in if it has moved. Open the stage's pull request into the integration branch.
    - Run at that commit every suite that tasks 2 to 7 name, and every unchanged suite that the design names for the files that the stage touches: the 15 test files that override `get_runtime`, the other text-generation suites, the feature-config suites, the four suites that build the shadow's documents, and the migration suites of both databases.
    - Run `GUARD_SUITE` and `PRESERVATION`, move `edge-cv-portal/infrastructure/cdk.out` aside, and run `TRACKED_CREDENTIALS` over the stage's commits.
    - Show that the stage changed nothing under `src/backend/alembic/`: `git diff --stat <base>..HEAD -- src/backend/alembic/` prints nothing, where `<base>` is the commit of `main` that the branch holds.
    - Design: DD23; DD28; "Invariants" (no device holds a revision of a database that a later LocalServer of `main` lacks); "Testing" ("What the repository's rules ask of a change that runs on a device").
    - Check: every suite is green at the candidate commit, the pull request's checks are green, the diff prints nothing, and the candidate's 40 characters are on record in `verification-notes.md`.
    - _Requirements: 21.1, 21.2_
  - [ ] 8.2 The Portal's frontend on the validating Portal **(owner's word)**
    - Owner's word for: a deploy of the Portal's frontend from the work branch to the validating Portal, which is a change in that AWS account and leaves that Portal's frontend at the candidate commit (open decision P4).
    - Deploy the Portal's frontend of the candidate commit, with the alert of task 6.7, while no build runs, of this work or of another session. Move `edge-cv-portal/infrastructure/cdk.out` aside after the deploy, and run `GUARD_SUITE` again.
    - Design: §9 (`pages/DeviceDetail.tsx`, the alert); `builds.md` ("Before dispatching any build", step 4).
    - Check: the device page of a device whose shadow holds no `gpuStandstill` shows no alert and is otherwise as before, and no build ran during the deploy.
    - _Requirements: 19.11, 21.1_
  - [ ] 8.3 The JP6 build **(owner's word)**
    - Owner's word for: a build on the Build Fleet of the validating Portal, which publishes the component `aws.edgeml.dda.LocalServer.arm64JP6` in that account.
    - Before the start, check that no other build runs: the Builds page of the Portal shows no job that runs or waits, `pgrep -af "gdk component build"` and `pgrep -af "build-custom.sh"` print nothing on a machine that builds by hand, and no Portal deploy runs. Then request one build of the JP6 target that names the 40 characters of the candidate commit.
    - Read the job's log for the Engine's layer: both pip steps install by hash, the two checksums of the patch of DD6 hold, the NVIDIA package equals its locked hash, `engine_env_check.py` passes and writes the record, which names the directories of the NVIDIA libraries, and `check_pip_constraints.py` runs twice, the second time under the venv's interpreter.
    - Put on record the growth of the image in the component's artifact and the build time, which the design could not settle before the first build.
    - If a security gate fails on a pinned package, stop and take the finding to the owner: the design names no way out, because the Bundle's pins leave no version to choose and no gate may be overridden.
    - Design: DD4 to DD10; "What the design could not settle, and why" (the build's security gates; the image's growth and the build time); `builds.md` ("Before dispatching any build").
    - Check: the job succeeded, and its log shows the in-image test gate and the security gates passing, with no gate overridden. The record names the variant, the commit, the growth and the build time.
    - _Requirements: 5.2, 21.1, 21.5_
  - [ ] 8.4 Stage 1 on a JetPack 6 device **(owner's word)**
    - Owner's word for: the deployment of the stage's LocalServer to a JetPack 6 device; a change of a host setting, because the Install step installs the Railgate_Unit; two reboots; and reads as root. The device keeps the stage's LocalServer and the unit afterwards (open decision P5).
    - Deploy the LocalServer that task 8.3 built. Record the unit's files with their owners and modes: `/usr/local/lib/dda/` and the script, of root with mode 0755, the env file with mode 0644, and the unit in `/etc/systemd/system/`.
    - Reboot. Record `railgate_enable` and `power/autosuspend_delay_ms` as read back, the journal's order, with the unit done before Docker and, on a station with the CSI camera, before the two camera units, the answer of `GET /system/gpu-power`, the shadow's `gpuStandstill`, which reads `null`, and that the web UI shows no banner and the Portal's device page no alert. Deploy a second time and reboot again, after which the same holds. Run a system suspend where the station uses one.
    - Throughout, record the GPU_Power_Status several times a second with the Railgating switch, and free memory and the setting of transparent huge pages before the run. If a load stands still, read the GPU_Power_Status and the process's state first; then the tester may reboot.
    - After the run, make a read that shows that DDA still infers, and watch the backend's health for the time of open decision P8 while the line's workflow runs, with the container's restart count and start time unchanged.
    - Design: DD18; DD19; Feature_Validation step 5 (the JetPack 6 part); Feature_Validation steps 13 and 14; "What the design could not settle, and why" (Railgating through a reboot and a deployment).
    - Check: the record in `verification-notes.md` holds each observation, by the kind of device and the versions of its software, and done point 4 of the stage holds. If the switch does not read `0` before Docker starts, the unit's exit code says why, and the stage is not done.
    - _Requirements: 19.2, 19.11, 21.6, 22.1, 22.3, 22.4_
  - [ ] 8.5 The JP7 build **(owner's word)**
    - Owner's word for: a build on the Build Fleet of the validating Portal, which publishes the component `aws.edgeml.dda.LocalServer.arm64JP7` in that account.
    - After task 8.4 has passed, and with the checks of task 8.3 that no other build and no Portal deploy runs, request one build of the JP7 target that names the candidate commit.
    - Read the job's log as in task 8.3, for the layer with the inputs of `jp7/`, and also for the apt step of `python3.12-venv` and `libpython3.12-dev` and for `check_dpkg_packages.py`, which passes against the list of task 4.2. Where the lines of the list were not read beforehand in task 4.2, this build ends at that check and prints them: the list and its record change in one commit, which is a new candidate, and the round begins again from task 8.1.
    - Put on record the image's growth and the build time, and stop for the owner if a security gate fails on a pinned package, as in task 8.3.
    - Design: DD4 to DD10; §3 "`src/backend/Dockerfile.jp7`"; "What the design could not settle, and why" (the build's security gates; the image's growth and the build time; the directories inside NVIDIA's packages and the lines that the JetPack 7 apt step adds).
    - Check: as task 8.3, and the log shows the apt step and `check_dpkg_packages.py` passing.
    - _Requirements: 5.2, 21.1, 21.5_
  - [ ] 8.6 Stage 1 on a JetPack 7 device **(owner's word)**
    - Owner's word for: the deployment of the stage's LocalServer to a JetPack 7 device, and a reboot. The device keeps the stage's LocalServer afterwards (open decision P5).
    - Deploy the LocalServer that task 8.5 built, and reboot. Record the answer of `GET /system/gpu-power`, with the status of the GPU's PCI device and no Railgating reading, the shadow's `gpuStandstill`, that the web UI shows no banner and the Portal's device page no alert, and that no Railgate_Unit is on the host.
    - Throughout, record the GPU_Power_Status at least once a second, and free memory and the setting of transparent huge pages before the run, with the rule of task 8.4 for a load that stands still.
    - After the run, make a read that shows that DDA still infers, and watch the backend's health for the time of open decision P8 while the line's workflow runs, with the container's restart count and start time unchanged.
    - Design: DD19; Feature_Validation steps 13 and 14.
    - Check: the record holds each observation, by the kind of device and the versions of its software, and done point 5 of the stage holds.
    - _Requirements: 19.11, 19.13, 21.6, 22.1, 22.3, 22.4_
  - [ ] 8.7 AMD64: the build, and stage 1 on a device of the amd64 target **(owner's word)**
    - Owner's word for: a build on the Build Fleet, which publishes the component `aws.edgeml.dda.LocalServer.amd64` in the validating Portal's account; the deployment to a device of the amd64 target; and the device put back afterwards on the LocalServer that it ran before (open decision P5).
    - After tasks 8.4 and 8.6 have passed, build the AMD64 variant of the candidate commit as in task 8.3: no other build and no Portal deploy runs, the request names the 40 characters, and the log shows the in-image test gate and the security gates passing with none overridden. Read the log for the `OK` line of each check of the lists, as `builds.md` asks of an AMD64 build. One request may name this variant and those of tasks 8.8, 8.9 and 8.11, because the Portal runs its jobs one after another; each of those tasks then reads its own job's log.
    - Deploy it to a device of that architecture and run the check of OD11: the on-hardware harness's existing stages for the device's capabilities; requests with each form of Sign_In that the device has on; the GPU-status route; the web UI and the HMI; and the backend's health for the time of open decision P8, with the container's restart count and start time unchanged.
    - Look at what stage 1 changed in the code that the device runs: `app.py`'s probe gives None, so `start_gpu_power_watch()` starts nothing and `GET /system/gpu-power` answers 404; the snapshot builder and `_maybe_report` run without a watch, so the shadow's document is today's, without `gpuStandstill`; the feature-config list comes through `get_features_text_generation()` without a watch; the web UI sends one request that gets 404 for each load of the application and shows no banner; the backend service's `DDA_RAINIER_TARGET` is empty; and the image holds the copy of `rainier_runtime`, which nothing imports.
    - Put the device back on the LocalServer that it ran before, and write the record.
    - Design: DD28; OD11; "Testing" ("What the repository's rules ask of a change that runs on a device"; "What runs on the devices of the other targets").
    - Check: the record in `verification-notes.md` names the kind of device and the versions of its software, the variant and the commit, what was exercised, and what was not verified.
    - _Requirements: 20.1, 21.1, 21.6_
  - [ ] 8.8 AMD64_NVIDIA: the build, and stage 1 on a device of the amd64 with NVIDIA target **(owner's word)**
    - Owner's word for: a build on the Build Fleet, which publishes the component `aws.edgeml.dda.LocalServer.amd64Nvidia` in the validating Portal's account; the deployment to a device of the amd64 with NVIDIA target; and the device put back afterwards on the LocalServer that it ran before (open decision P5).
    - Build the AMD64_NVIDIA variant of the candidate commit after the build of task 8.7 has ended, under the rules of task 8.3 and with the allowance of task 8.7.
    - Deploy it to a device of that architecture, and run the check of OD11 and the look at what stage 1 changed as in task 8.7. This image registers the Text_Generation_API for llama.cpp: with no watch installed, a request for a model and `GET /text-generation/models` answer as before.
    - Put the device back on the LocalServer that it ran before, and write the record.
    - Design: DD28; OD11; "Testing" ("What the repository's rules ask of a change that runs on a device"; "What runs on the devices of the other targets").
    - Check: the record in `verification-notes.md`, as in task 8.7.
    - _Requirements: 20.1, 21.1, 21.6_
  - [ ] 8.9 JP5: the build, and stage 1 on a JetPack 5 device **(owner's word)**
    - Owner's word for: a build on the Build Fleet, which publishes the component `aws.edgeml.dda.LocalServer.arm64JP5` in the validating Portal's account; the deployment to a JetPack 5 device; and the device put back afterwards on the LocalServer that it ran before (open decision P5).
    - Build the JP5 variant of the candidate commit after the build of task 8.8 has ended, under the rules of task 8.3 and with the allowance of task 8.7.
    - Deploy it to a JetPack 5 device, and run the check of OD11 and the look at what stage 1 changed as in task 8.7. The Load_Watchdog runs on this device: its reports are today's, and the host holds no Railgate_Unit (D19).
    - Put the device back on the LocalServer that it ran before, and write the record.
    - Design: DD28; OD11; "Testing" ("What the repository's rules ask of a change that runs on a device"; "What runs on the devices of the other targets").
    - Check: the record in `verification-notes.md`, as in task 8.7.
    - _Requirements: 20.1, 21.1, 21.6_
  - [ ] 8.10 Generic ARM64: the build by hand, and stage 1 on a device of the generic ARM64 target **(owner's word)**
    - Owner's word for: a build by hand on an arm64 machine that the owner names, which publishes the component `aws.edgeml.dda.LocalServer.arm64` in the validating Portal's account; the deployment to a device of the generic ARM64 target; and the device put back afterwards on the LocalServer that it ran before (open decision P5).
    - The Build Fleet does not offer this variant. Build it with `./gdk-component-build-and-publish.sh aarch64 cpu` in a working tree at the candidate commit, only while no job of the Build Fleet runs or waits and `pgrep -af "gdk component build"` and `pgrep -af "build-custom.sh"` print nothing on that machine: after the job of task 8.9 has ended and before the build of task 8.11 is requested, or after the last job where one request named the four variants of the Build Fleet. Its log shows the in-image test gate and the security gates passing with none overridden.
    - Deploy it to a device of that architecture, and run the check of OD11 and the look at what stage 1 changed as in task 8.7.
    - Put the device back on the LocalServer that it ran before, and write the record.
    - Design: DD28; OD11; "Testing" ("What the repository's rules ask of a change that runs on a device"; "What runs on the devices of the other targets").
    - Check: the record in `verification-notes.md`, as in task 8.7.
    - _Requirements: 20.1, 21.1, 21.6_
  - [ ] 8.11 ARM64_NVIDIA: the build, and stage 1 on a device of the arm64 with NVIDIA target **(owner's word)**
    - Owner's word for: a build on the Build Fleet, which publishes the component `aws.edgeml.dda.LocalServer.arm64Nvidia` in the validating Portal's account; the deployment to a device of the arm64 with NVIDIA target; and the device put back afterwards on the LocalServer that it ran before (open decision P5).
    - Build the ARM64_NVIDIA variant of the candidate commit as the last of the Build Fleet's builds of the round, under the rules of task 8.3 and with the allowance of task 8.7. It comes last because it is the longest build and shares its Dockerfile and its lists with JP7. Its log shows the Engine's layer as in task 8.5, and it is the third image whose security gates run with the pinned packages.
    - Deploy it to a device of that architecture, and run the check of OD11 and the look at what stage 1 changed as in task 8.7. This image registers the Text_Generation_API for vLLM: with no watch installed, a request for a vLLM model and `GET /text-generation/models` answer as before.
    - Record also that the image holds the Engine_Environment, that no Engine starts, and that `GET /system/gpu-power` answers 404: the recipe sets no `DDA_RAINIER_TARGET`, and the Model is not offered on this target (Req 20.4).
    - Put the device back on the LocalServer that it ran before, and write the record.
    - Design: DD28; OD5; OD11; "Testing" ("What the repository's rules ask of a change that runs on a device"; "What runs on the devices of the other targets"); "What the design could not settle, and why" (the build's security gates).
    - Check: the record in `verification-notes.md`, as in task 8.7, with the three observations on the Engine_Environment.
    - _Requirements: 20.1, 20.4, 21.1, 21.6_
  - [ ] 8.12 The record and the merge
    - Complete the record of stage 1 in `verification-notes.md`: the candidate commit; each build by its variant and its commit; each device check by the kind of device and the versions of its software; what was exercised, with its figures; what was not verified; and what the round settled of what the design could not settle: the security gates, the growth of each image and of its build time, the directories inside NVIDIA's packages, the lines of the JetPack 7 apt step, the path of the JetPack 7 GPU's status, and Railgating through a reboot and a deployment.
    - Read the stage's "Done when" point by point against the record, and tick the tasks of the stage on the spec branch.
    - Merge `feat/rainier-vl-engine-stage1` into `feat/rainier-vl-engine` by a merge commit. Its message and the pull request say what was verified on which kind of device, from which built component, and what was not verified, and they hold no route, login, account, name of a device or line of a raw output.
    - Design: DD28; "Testing" ("What the repository's rules ask of a change that runs on a device"); `builds.md` (the check on a device before the commit; "Device access in tracked files").
    - Check: each of the nine points of "Done when" holds, `TRACKED_CREDENTIALS` passes on the record and over the commits that the merge adds, and the head of the integration branch is the merge commit.
    - _Requirements: 1.9, 2.2, 21.6, 22.8_
