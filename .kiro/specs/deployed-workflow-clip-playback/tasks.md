# Implementation Plan: Clip playback for deployed workflows on the device

## Overview

This plan carries out `design.md`.

- **Part A:** LocalServer lists and serves the clips that a producer publishes for a deployed workflow, keeps the clip folder within a bound, and the deployed workflow's page of the device web UI lists and plays them.
- **Part B:** the clip uploader, task 16. The owner decided on 2026-12-12 that it is built in this stage (Q1 of `requirements.md`), so that the ref that is pushed and built holds it. It is off until a device's configuration turns it on.

Order of work:

1. The backend package `workflow_engine/clips/`: the store, the media response, the bound. Each module comes with its tests.
2. The two routes and the start-up wiring, then a backend checkpoint.
3. The device web UI: the API client and the pure helpers, then the Clips section, then a UI checkpoint.
4. Documentation.
5. Integration on a development machine: the protocol over HTTP under both framework generations, a browser driven by a script, a cost guard, and a rehearsal with the first producer.
6. The clip uploader: the module, its additions to Part A's files, its tests, its documentation and its checks on a development machine.
7. After the owner's go-ahead: the branch pushed without a pull request, a JetPack 6 build of it, and the check on a device from that build (`.kiro/steering/builds.md`).
8. At the pull request: the branch brought up to date with `main`, the change log entry, and a step for the backend tests in the repository's checks.

**State on 2026-12-19.** Tasks 1 to 16 and 18 are done. Task 17, the pull request, is open: the pull request is opened, three of the task's four points are done, and the builds of the other variants are for the owner to decide.

- Tasks 1 to 10, 11.1 and 16.1 to 16.5 were done on a development machine, and their results are in "Results on the branch" and under the tasks.
- After the review and the owner's go-ahead of 2026-12-13 the branch was pushed without a pull request, the JetPack 6 component 1.0.87 was built from the pushed commit `5083f5c2`, and tasks 13 to 15 and 16.6 were carried out on one JetPack 6 device. Their results are in "Results on a device" and under the tasks.
- Task 18 is a follow-up of two points in the Clips section, done on a development machine on 2026-12-14. Its results are in "Results of the follow-up". The component 1.0.87 does not hold it, so the device of tasks 13 to 15 did not have it until it was moved to the second build on 2026-12-18.
- On 2026-12-15 the branch took in `main` by a merge commit, was pushed again, and the JetPack 6 component 1.0.90 was built from the pushed commit `9868c07b`. It holds task 18.
- On 2026-12-17, for the pull request, the branch took in `main` again, and gained the change log entry and a step for its backend tests in the repository's checks. The results of both merges and of the second build are in "Results at the pull request".
- On 2026-12-18 the pull request was opened, and the repository's checks ran on the branch for the first time. Each succeeded. `main` then changed the job that runs the backend tests, so the branch took in `main` a third time, and its step in that job was brought in line with the job's new rule. "Results at the pull request" has the checks and the third merge.
- On 2026-12-18, after the pull request was opened, the device of tasks 13 to 15 was moved from the component 1.0.87 to 1.0.90 and was checked there: the version change, what ran on the device before, the published clips, and task 18 in three browsers. "Results at the pull request" has the results.
- On 2026-12-19 `main` changed the job that runs the backend tests a second time: it gained a step of its own in the job's virtual environment. The branch took in `main` a fourth time, and two comments that count the steps of that environment were brought in line. "Results at the pull request" has the fourth merge.
- Later on 2026-12-19 `main` gained six more pull requests, and two of them put an entry into the Portal's change log where this change has its own. The branch took in `main` a fifth time, and the change log holds the entries of both, this change's first. "Results at the pull request" has the fifth merge.

**No task is optional.** The tests are part of each task, so the `*` marker of other plans is not used.

**Property tests** use Hypothesis, one tag per property: `**Feature: deployed-workflow-clip-playback, Property N: <title>**`. They set `@settings(deadline=None)` and no example count: the profile of `test/backend-test/workflow_engine/conftest.py` gives 25 examples, and a checkpoint runs them with `HYPOTHESIS_PROFILE=ci`, which gives 100.

**Commits** (Requirement 12.6): the Build Fleet builds from a pushed ref, so the commits on the feature branch come before the device check. Each commit message says what was run and with what result, and what was not yet verified on a device. The change is not proposed for `main` before task 13 has passed.

**Evidence.** Every result named in a checkpoint is the output of a script. The scripts and their outputs are kept in the task folder `.agents/tasks/DefectDetectionApplication-speed-pose-playback-2026-12-12/`, which is not part of the repository. Those of task 18 are in `.agents/tasks/DefectDetectionApplication-speed-pose-playback-followup-2026-12-14/`. Those of the merges, of the second build, of its check on a device and of task 17 are kept with the records of that work, which are not part of the repository either.

### Verification commands

Run from the repository root unless a command changes directory.

- `BACKEND_HOST_PYTEST <files>`, the framework generation of `src/backend/requirements.txt` (Python 3.11, FastAPI 0.109.2, Starlette 0.36.3):

  ```
  PYTHONPATH=src/backend:test/backend-test uv run --no-project --python 3.11 \
    --with pytest --with hypothesis --with sarge --with testfixtures \
    --with fastapi==0.109.2 --with uvicorn==0.23.2 --with pydantic==2.6.4 --with sqlalchemy==2.0.21 \
    --with httpx==0.24.1 --with asgi-correlation-id==4.2.0 --with structlog==22.1.0 \
    --with pyyaml==6.0.1 --with marshmallow==3.26.2 \
    python -m pytest <files> -q -p no:cacheprovider
  ```

- `BACKEND_JP6_PYTEST <paths>`, the generation of the JetPack 6 image (Python 3.10, FastAPI 0.162, Starlette 1.7), in a locally built `flask-app:latest`:

  ```
  docker run --rm -v <copy of the tree>:/work/repo -w /work/repo \
    -e PYTHONPATH=/work/repo/src/backend:/work/repo/test/backend-test flask-app:latest bash -lc \
    'for PY in python3.11 python3.10; do $PY -c "import fastapi, pydantic" 2>/dev/null && break; done; \
     $PY -m pip install --no-cache-dir --quiet pytest sarge testfixtures hypothesis; \
     $PY -m pytest <paths> -q -p no:cacheprovider'
  ```

- Two rules for both backend commands:
  - **Run them on a copy of the tree.** `test/backend-test/conftest.py` creates and removes `test/backend-test/utils/tmp/` in the tree it runs in.
  - **Do not mount the tree at `/repo`.** The repository root has an `__init__.py`, so pytest puts the parent of the mount point first on `sys.path`. With `/repo` that parent is `/`, where the backend image keeps its own copy of the backend, and the tests then import the image's code, not the tree's. A new module fails to import, and a changed one is tested in its old form. `/work/repo` has a parent that holds nothing else. Since the merge of 2026-12-15 the branch holds `main`'s correction of this: the root `__init__.py` is gone, `test/backend-test/conftest.py` fails a run that imported backend code from outside the tree, and `.kiro/steering/builds.md` teaches the container command with `/work/repo` and `python3`. The runs of "Results at the pull request" use that command.
- `GUARD_SUITE` and the preservation suite: the commands of `.kiro/steering/builds.md`, "Before dispatching any build", step 5, and "Security preservation gate", step 3. The preservation suite reads files and imports no backend module, so the mount point does not matter to it.
- `GATE_SUITES`: the steps of `.github/workflows/build-gate-suites.yml`, each run by its own command from the repository root.
- `DEVICE_FRONTEND_TEST <paths>` = `cd src/frontend && npm ci --ignore-scripts && CI=true npx react-scripts test --watchAll=false <paths>`. `--ignore-scripts` keeps the package's `prepare` script from changing the repository's `core.hooksPath` and keeps Cypress from downloading its binary.
- `DEVICE_FRONTEND_BUILD` = `cd src/frontend && npx react-scripts build`, without `CI=true`, as `src/frontend/Dockerfile` builds it. With `CI=true` the lint warnings the tree has today fail the build.

### Results at the base

At `origin/main` `f076f56d`, on 2026-12-12, on a development machine:

| Suite | Result |
|---|---|
| `BACKEND_JP6_PYTEST test/backend-test/workflow_engine` | 3481 passed, 3 skipped |
| The ten unit-test files of the build gate (`build-custom.sh:306-315`), in the JetPack 6 image | 139 passed |
| The preservation suite in the build's form, in the JetPack 6 image | 174 passed, 13 skipped |
| `GUARD_SUITE` | 4 passed, 3 skipped |
| `GATE_SUITES`: the audits, the preservation suite, the fix-checking suites, the station setup suites | every command exits 0 |
| The three catalog tests of `test/backend-test/mcp_edge` that parse all of `src/backend` | 216 passed |
| `DEVICE_FRONTEND_TEST` (all tests) | 51 suites passed, 1 failed: the first row below |
| `DEVICE_FRONTEND_BUILD` | compiles |

Tests that fail at the base. A task neither fixes nor hides them, and "passes" below means: passes apart from these.

| Test | What happens |
|---|---|
| `src/frontend/src/components/deployed-workflow/details/DeployedWorkflowDetails.exploration.test.tsx`, "renders any non-empty name as the primary identity (property, 2.3)" and "renders a "Name" field for any non-empty name (property, 2.4)" | Each fails when fast-check draws a name with a leading or trailing space, and passes otherwise: 8 of 12 runs of the file at the base had such a failure. A failure of these tests with such a counterexample is the base's failure. |
| `test/backend-test/api-endpoints/test_workflows_api.py::TestWorkflows::test_load_input_image_for_triton` | It fails in the JetPack 6 image on the development machine. |
| The stream camera components gate of `build-custom.sh` | It does not finish in the JetPack 6 image on a machine with 48 CPUs. It is not run there, and runs in the build. |

### Results on the branch

On a development machine, on 2026-12-12 and 2026-12-13, on the trees the branch holds: `src/backend` `68c6f5ee`, `test/backend-test` `3114842d`, `src/frontend` `7e593d7b` (`git rev-parse HEAD:<path>`). Each output names the tree it ran on.

| Check | Result |
|---|---|
| The seven new backend test files with `HYPOTHESIS_PROFILE=ci`, in an image with FastAPI 0.109.2 and Starlette 0.36.3 (Python 3.11.16) | 875 passed |
| The same in the JetPack 6 image (Python 3.10.12, FastAPI 0.162.5, Starlette 1.7.0) | 875 passed |
| `BACKEND_JP6_PYTEST test/backend-test/workflow_engine` | 4356 passed, 3 skipped: the base's 3481 and the 875 new tests |
| The real application in the JetPack 6 image: `test_workflows_api.py` and `test_authorize_request.py`, and a probe of the two routes | 56 passed, 1 failed, which is the base's failure above; the probe passes 24 of 24 checks |
| The ten unit-test files of the build gate, in the JetPack 6 image | 139 passed |
| The preservation suite in the build's form, in the JetPack 6 image | 174 passed, 13 skipped |
| `GUARD_SUITE` | 4 passed, 3 skipped |
| `GATE_SUITES`, with `test/backend-test/test_py310_compat.py` | each of the 13 commands exits 0 |
| The three catalog tests of `test/backend-test/mcp_edge` | 216 passed |
| `DEVICE_FRONTEND_TEST`, the three new test files | 3 suites, 110 tests passed |
| `DEVICE_FRONTEND_TEST`, all tests | 55 suites passed, 511 tests passed, 1 skipped, none failed |
| `npx tsc --noEmit`, `npx eslint --max-warnings 0` on the new and the changed files, Prettier 3 on the new files | clean |
| `DEVICE_FRONTEND_BUILD` | compiles |
| The protocol over HTTP, 50 clips of the first producer, under each framework generation (10.1) | 32 of 32 checks under each |
| The same with the clip uploader on, against a stand-in for the cloud (16.5) | 36 of 36 checks under each |
| The uploader with the S3 client of a backend image, without a network, in the JetPack 6, 5 and 7 images, over HTTPS and over HTTP (16.5) | 41 of 41 checks in each of the six runs |
| What holds the bandwidth limit, and the pieces in which the client sends an object, in the same images over both transports (16.5) | 4 of 4 checks in each of the six runs of either |
| The worker's wait between two clips with a real thread, and a switch-off during it, in the same images over both transports (16.5) | 5 of 5 checks in each of the six runs |
| The check with which the review measured the bandwidth limit, unchanged, in the JetPack 6 image (16.5) | none of its 9 backlogs above the limit |
| The scripted browser (10.2 and 16.5) | Chromium 153, Firefox 155 and WebKit 26.6 on the JetPack 6 image's generation: 69 of 69 checks, and 75 of 75 with the uploader on. Chromium on FastAPI 0.109.2: 24 of 24 |
| The cost guard (10.3) | 5 of 5 pass marks under each generation, and the same with the uploader configured and at rest |
| The publisher rehearsal (10.4) | 33 of 33 checks, the three browsers on the helper's newest clip among them |
| The specification against the branch, the identifier scan and the tracked-paths check (11.1) | 18 of 18 checks; no identifier, with the scan's control at 6 of 6, and no media or model file; every tracked path passes |

**Not verified on a development machine:** anything on a device and an upload to a real bucket, which "Results on a device" has; Safari, a browser on a phone and any variant other than JetPack 6, which stay open; and CodeQL, which ran at the pull request ("Results at the pull request"). The Notes say more.

### Results on a device

On one JetPack 6 device, on 2026-12-13, with the component version 1.0.87 that the Build Fleet built from the pushed commit `5083f5c2`. Until then the device ran version 1.0.85 of the variant, with three models and three earlier workflow registrations.

| Check | Result |
|---|---|
| The build (task 12): one job for the JetPack 6 variant, with the commit's SHA as its ref | Succeeded at the first try in 32 minutes and published 1.0.87 as the variant's newest version. The job's source ref and the build agent's log name the pushed commit, and the published backend image holds the commit's files. In the image: 139 backend unit tests, the stream camera components gate with 22 tests, the preservation suite with 174 passed and 13 skipped, and the security suites passed |
| The version change (13) | Healthy on 1.0.87 408 s after the deployment was created. The backend did not answer for 13 s and the device web UI for 7 s. The three models were ready again by themselves after 2 min 47 s. No restore was needed |
| `/aws_dda/clips` (13) | Created by LocalServer: `dda_admin_user:dda_admin_group`, mode 770 |
| Clips of the first producer, published by its session tool as a user that is not root and has the group (13) | 123 clips, 1.81 GB. The list has 123 and skips none, every whole read over HTTP has the SHA-256 of its record, and every faces mark equals its record: 13 of 13 checks. Nine clips, one per kind and picture size, decoded on the device, have the frame counts of their records |
| The files of this change in the running backend container (13) | The eight backend files have the SHA-256 of the commit's files, and the device serves the web UI bundle of the published image |
| The protocol script of 10.1 against the device, for a 30 MB clip (13) | 17 of 17 checks. Three of its cases were not run there: they write into the clip folder or need the stand-in's probe |
| The browser script of 10.2 against the device's own web UI (13) | Chromium 153, Firefox 155 and WebKit 26.6: 72 of 72 checks. In each engine three clips play and are sought in |
| What ran on the device before (13) | Its registrations, models and components read as before. The backend's container kept its start time and its restart count of 0 in 80 samples, one a minute. A manual run of an earlier workflow ended after the change as it ended before it |
| New clips while a workflow and its producer run (14) | Three producer runs published 6, 18 and 45 clips, and each is listed with the bytes the producer wrote. On a page left open in the three browsers during the first run, each of its six new rows appeared 1.3 to 10.2 s after its `publishedAt`, without a reload, and the clip played: 36 of 36 checks |
| Requirement 11.5 (14) | In three rounds the minute with ten whole reads of a 30 MB clip had 100.0 %, 99.9 % and 100.5 % of the runs of the minute before, at about 150 runs a minute. The backend did not restart |
| The bound, over a soak of 30 minutes of runs (14) | With `workflowClips.retentionBytes` merged to 2,480,592,067 for 67.5 minutes, the bytes in use were at most the bound in each of the 555 samples after the first pass that reached it, the bytes on disk were at most 54 MiB above it between two passes, the 89 clips that were removed were the oldest, and nothing restarted: 11 of 11 checks. The nucleus handed the number over as a float with a whole value |
| The upload test (16.6) | On for 13.5 minutes, with `requireFaceBlur` true and `maxBytesPerSecond` 524,288. The 24 clips of the last 24 hours, 252 MB, arrived as 48 objects, each at its first try, and each media object read back has the SHA-256 of the device's record. The device's interface sent 470,692 B/s on average, 89.8 % of the limit. Neither configuration revision restarted LocalServer |
| The end state (15) | The device keeps 1.0.87, the published clips, and the workflow deployed and paused with its stream stopped. The way back to 1.0.85 is written down and was not deployed |

**Not verified on a device:** the token path of the media route with sign-in on; Safari, a browser on a phone and the owner's own browser; an upload to a bucket in another region; an upload that fails and is tried again; any variant other than JetPack 6. The Notes say more.

### Results of the follow-up

On a development machine, on 2026-12-14, after task 18. `src/frontend` is the tree `4b1f4eea` (`git rev-parse HEAD:src/frontend`). `src/backend` and `test/backend-test` are the trees of "Results on the branch". Each output names the tree it ran on.

| Check | Result |
|---|---|
| `DEVICE_FRONTEND_TEST`, the three clip test files | 3 suites, 118 tests passed |
| `DEVICE_FRONTEND_TEST`, all tests, as one jest process for each test file | 55 test files passed, 519 tests passed, 1 skipped, none failed |
| `npx tsc --noEmit`, `npx eslint --max-warnings 0` on the files of the change, Prettier 3 on the files the branch added | clean |
| `DEVICE_FRONTEND_BUILD` | compiles |
| The Kind column in a scripted browser, in Chromium 153, Firefox 155 and WebKit 26.6 (18.1) | Every row of every page shows the name of its record's kind: 31 of 31 checks over a folder of 51 clips, one of them of a kind without a name; 25 of 25 over the records of the 192 clips that the device of task 13 listed; 25 of 25 over the records that the first producer's publisher writes for its 250 clips |
| The table in windows of 1280, 1440 and 1920 px, in the same browsers (18.2) | 15 of 15 checks with nine columns and 24 of 24 with ten. At 1280 px the Download link of each of the ten rows is in view and answers a click, without scrolling sideways. The nine columns still fit at 1440 and at 1920 px, and the ten at 1920 px |
| The table in windows of 1024, 768, 480 and 320 px, nine columns, in the same browsers (18.2) | 21 of 21 checks. At 1024, 768 and 480 px the Actions column is sticky and the Download link of each of the ten rows is in view. At 320 px the table's place is 240 px, Cloudscape leaves the column unstuck, and the links scroll with the table |
| A window made narrower while the page is open, from 1440 to 1280 px, five times in each browser with the check only reading the page and five times with it asking for animation frames (18.2) | 9 of 9 checks. The column is sticky and the links are in view within 0.1 s in Chromium and Firefox. In the WebKit build of the test: within 0.3 s with the animation frames, and after 31 ms to 5.8 s with the page only read |
| The scripted browser of 10.2 and 16.5 again, reading the kinds by their names | Chromium 153, Firefox 155 and WebKit 26.6 on the JetPack 6 image's generation: 69 of 69 checks, and 75 of 75 with the uploader on. Chromium on FastAPI 0.109.2: 24 of 24 |
| The backend checks of "Results on the branch" again: the seven new test files under both framework generations, the engine suite, the real application, the build gate's unit tests, the preservation suite, `GATE_SUITES` and the three catalog tests | As there: 875 passed under each generation; 4356 passed, 3 skipped; 56 passed and 1 failed, which is the base's failure, with the probe at 24 of 24; 139 passed; 174 passed, 13 skipped; each of the 13 commands exits 0; 216 passed |
| The specification against the branch, the identifier scan and the tracked-paths check | 19 of 19 checks, one of them new for task 18; no identifier, with the scan's control at 6 of 6, and no media or model file; every tracked path passes |

**Not verified by the follow-up:** anything on a device, because no build held task 18 then, which "Results at the pull request" has for the second build; Safari and a browser on a phone, and so what Safari does when its window is made narrower. In the WebKit build of the test a click on a Download link opens the clip instead of saving it, as before.

### Results at the pull request

After the follow-up the branch took in `main` five times, each time by one merge commit, and was built once more. The first two merges had no conflict. The third and the fourth, after the pull request was opened, had conflicts in comments of the files of the repository's checks: the third two, the fourth five. The fifth had one conflict, in the Portal's change log, where both sides had put entries in the same place. No merge and no later commit changed one of the 24 files of this change outside this specification: each is at the head what it was at `2db2151c`. After the pull request was opened, the second build was checked on the device of tasks 13 to 15.

**The merge of 2026-12-15 and the second build.** `main` at `7578f24f` was merged into the branch at `2db2151c`, which gave `9868c07b`. That commit was pushed and built. On a development machine, on the merged tree:

| Check | Result |
|---|---|
| The suites of "Results of the follow-up" | 15 of 17 groups give what `2db2151c` gave, among them 875 passed under each framework generation, 4356 passed and 3 skipped in the engine suite, and 69, 75 and 24 checks of the scripted browser. One differs and one is new, and `main`'s own change explains both: the device web UI's whole suite has 56 test files and 551 tests passed, 1 skipped, with a test file that `main` added; and the two steps of `GATE_SUITES` that `main` changed or added, run for the first time, pass with 695 and 42 tests, as on `main`'s own tree |
| The protocol over HTTP, the cost guard and the uploader with the S3 client of the backend images (10.1, 10.3, 16.5) | Each of the 32 outputs gives what it gave at `5083f5c2`: 32 of 32 and 36 of 36 checks under each framework generation, 5 of 5 pass marks in each of four runs, and 41, 4, 4 and 5 checks in each of the six runs |
| The specification against the branch, the identifier scan and the tracked-paths check | 19 of 19 checks; no identifier in what the branch adds to `main`, with the scan's control at 6 of 6, and no media or model file; every tracked path passes |
| The build: one job for the JetPack 6 variant, with the pushed commit's SHA as its ref | Succeeded at the first try in 18 minutes and published 1.0.90. The job's source ref and the build agent's log name the pushed commit, and the published backend image holds the commit's files. In the image: 139 backend unit tests, the stream camera components gate with 22 tests, the preservation suite with 174 passed and 13 skipped, and the other security suites, each with the counts of 1.0.87 |
| What the published images hold, read from the images | The device web UI's image holds task 18: the four names of the kinds, and the Actions column sticky without a condition. A build of the commit on a development machine gives the image's 12 files byte for byte. The backend image holds the eight backend files of this change as the commit has them |
| Third-party packages against 1.0.87 | Four differ: `boto3` and `botocore` are 1.45.0 where 1.0.87 has 1.44.23, `s3transfer` is 0.19.4 where it has 0.19.3, and one Debian package has a newer revision. The uploader's four checks of 16.5 pass on a development machine with the S3 client copied out of the published image, in 8 of 8 runs |

**The merge of 2026-12-17, for the pull request.** `main` at `46d4de64` was merged into the branch at `9868c07b`, which gave `cc22a407`. Since `7578f24f` `main` had gained five pull requests with 53 files, none of them a file of this change. On a development machine:

| Check | Result |
|---|---|
| The suites of "Results of the follow-up", on the merged tree | 16 of 17 groups give what `9868c07b` gave: 875 passed under each framework generation; 4356 passed and 3 skipped in the engine suite; 56 passed and 1 failed in the real application, which is the base's failure and fails on `main`'s own tree as well, with the probe at 24 of 24; 139 passed; 174 passed, 13 skipped; each of the 13 commands of `GATE_SUITES` exits 0; 216 passed; 118 tests in the three clip test files of the device web UI, and 56 test files with 551 tests passed, 1 skipped in its whole suite; types, lint and formatting clean; the production build compiles; 69, 75 and 24 checks of the scripted browser; the specification check as it was before the pull request, 19 of 19. One group differs, and `main`'s own change explains it: the build script suites pass with 104 tests where they passed with 42, with the two test files that `main` added, as on `main`'s own tree |
| The protocol over HTTP, the cost guard and the uploader with the S3 client of the backend images, on the merged tree | Each of the 32 outputs gives what it gave at `5083f5c2`: 32 of 32 and 36 of 36 checks under each framework generation, 5 of 5 pass marks in each of four runs, and 41, 4, 4 and 5 checks in each of the six runs |
| The step "Workflow clip suites" as the job ran it at `55800f9c`: Python 3.11, a virtual environment of its own with the pinned packages, `--noconftest`, as a user that is not root | 875 passed |
| Every step of the job "Run the suites that need no image", as the workflow file had them at `55800f9c` | Each of the 12 steps that run on a development machine exits 0, with 2042 tests passed and 34 skipped in its pytest runs and 69 in its bats run. The job's two actions and its install step are GitHub's and were not run. 13 of the skipped tests need `jq`, which the job installs and the development machine does not have |
| The specification against the branch, the identifier scan and the tracked-paths check, at `55800f9c` | 20 of 20 checks, one of them new for the pull request; no identifier in what the branch adds to `main`, with the scan's control at 6 of 6, and no media or model file; every tracked path passes |

**The pull request and the repository's checks, 2026-12-18.** The pull request was opened with the head `55800f9c`. The repository's checks then ran on this branch for the first time, on GitHub's merge of that head into `main` at `46d4de64`, which has the head's own tree:

| Check | Result |
|---|---|
| "Run the suites that need no image", which `main` requires | Succeeded. Its step "Workflow clip suites" collected the 875 tests of the seven backend test files and passed 875, on x86_64 for the first time. The job's pytest runs give 2055 passed and 21 skipped in sum, and its bats step 69 ok |
| "Check tracked paths", which `main` requires | Succeeded, for 7,792 paths |
| CodeQL: the analyses of C and C++, of JavaScript and TypeScript and of Python, and the result "CodeQL" | Each succeeded. The result is "No new alerts in code changed by this pull request". Each of the three analyses has no result in what the pull request changes, and their logs name each of the 22 code files that the change adds or changes among the files they read |

No check ran the three frontend test files.

**The merge of 2026-12-18, after the pull request was opened.** After the opening `main` gained pull request 224. It changes the job "Run the suites that need no image": every Python package of the job now comes from two lists of exact versions in `.github/build-gate-suites/`, one virtual environment serves the steps whose tests import the backend's packages, and two suites of the vLLM runtime run in the job. `main` at `1f209aa5` was merged into the branch at `55800f9c`, which gave `eb9eec9a`. `main` had changed four files, none of them under `src/` or `test/`. One is the workflow file, which this change changes too, and git reported two conflicts in it, both in the comment at its head, in the two sentences that list the job's suites. They now name the suites of both sides, in the order of the job's steps. The step "Workflow clip suites" was then changed to run in the job's virtual environment, and the list of that environment gained SQLAlchemy and `greenlet` (design 23). On a development machine, at `8846b19b`:

| Check | Result |
|---|---|
| The job's virtual environment, built from the two lists as the job's install step builds it | 35 packages: the 33 of `main` at `main`'s versions, SQLAlchemy 2.0.21 and `greenlet` 3.5.6. `pip check` passes. Without the line for `greenlet` it fails |
| The step "Workflow clip suites" in that environment, and in the environment of `main`'s lists | 875 passed in the first. In the second it fails at collection, and the one module that is missing is `sqlalchemy` |
| The three other steps that run in that environment | Each gives in it what it gives in the environment of `main`'s lists, test by test: 695 passed; 50 passed; 190 passed and 3 skipped |
| Every step of the job "Run the suites that need no image", as the workflow file of `8846b19b` has them, the install step without its two lines that install into the runner | Each of the 15 steps exits 0, with 2282 tests passed and 37 skipped in its pytest runs and 69 in its bats run. 13 of the skipped tests need `jq`, which the job installs and the development machine does not have |
| The specification against the branch, the identifier scan and the tracked-paths check | 20 of 20 checks; no identifier in what the branch adds to `main`, and no media or model file; every tracked path passes |

**The second build on a device, 2026-12-18.** After the pull request was opened, the device of tasks 13 to 15 was moved from the component 1.0.87 to 1.0.90, the published component of the second build, by a deployment revision that changed the LocalServer version only. After the version change the device was read and not changed: no workflow run and no stream was started, and the upload stayed off. The browsers ran on a development machine, against the device's own web UI:

| Check | Result |
|---|---|
| The version change | Healthy on 1.0.90 409 s after the deployment was created. The backend did not answer for at most 16.4 s and the device web UI for at most 7.2 s. The three models were ready again by themselves after 2 min 58 s. No restore was needed: 19 of 19 checks |
| The files of the second build on the device | The backend names 1.0.90, and both containers run the published images. Each of the 430 files of the commit `9868c07b` that the backend image copies has the commit's content in the running container, the eight backend files of this change among them. The device serves each of the 12 files of the published web UI image: 28 of 28 checks |
| What ran on the device before | Of 145 facts that were read before the version change and after it, 135 are the same and 10 differ, each by the version change. The three models, the earlier registrations and the paused workflow read as before. The backend's log on 1.0.90 holds no traceback, and no message at the level warning or error that 1.0.87 does not log too: 27 of 27 checks |
| The published clips | The list is the list of before the version change, entry for entry: 192 clips, none skipped. Each whole read over HTTP has the SHA-256 of its record, in three reads of the 192 clips, and the version change wrote none of the clip files: 14 of 14 checks. A fourth read, at the end of the checks, gave the same |
| The Kind column and the filter by kind (18.1), in Chromium 153, Firefox 155 and WebKit 26.6 | Each of the 192 rows shows the name of its record's kind: 73 rows read Analyzed frames, 71 Every frame, 24 Flagged moment, analyzed frames, and 24 Flagged moment, every frame. The filter offers the four names, and each choice lists exactly the clips of that kind |
| The Actions column in a window of 1280 px (18.2), in the same browsers | Over its 20 pages the table is 90 to 136 px wider than its place, and the Actions column is sticky. The Download link of each of the 192 rows is in view and is the topmost element at its centre. A click on a link made the browser ask the device for the clip: 192 of 192 clicks in Chromium and in Firefox. In the WebKit build of the test, where a click opens the clip in the page's place, the check clicked each row of the first page and the first and the last row of each further page: 48 of 48 clicks |
| Playing, in the same browsers | In each engine five clips, one of each of the four kinds among them, have the duration and the picture size of their records, play, and are sought in |
| The browser script of task 13 again | Each of the 72 checks that passed against 1.0.87 on 2026-12-13 passes against 1.0.90 |
| The three browser scripts, by their own counts | 75 of 75, 34 of 34 and 24 of 24 checks. The judgement over them: 53 of 53 checks |

One of the three browser scripts, the check of the window of 1280 px, passed 18 of 21 checks at its first run. The three that did not pass were of the WebKit build of the test. Each failed on one condition, that the page raises no error, while every measure of the table was as wanted. In that build a click on a Download link opens the clip in the page's place, and a request that the page begins before the clip arrives fails in the page. Chromium and Firefox raised no error. The script was changed to list such an error apart, and its second run passed 24 of 24 checks. What Safari does there was not checked.

The first whole read of the 192 clips after the version change took 44.0 s, where the same read took 10.0 s on 1.0.87 before it. The three later reads took 12.4 s, 9.9 s and 10.9 s. Every clip had the hash of its record in each read. Why the first read was slower was not shown.

**The first merge of 2026-12-19.** After `8846b19b` `main` gained pull requests 228 and 229. Pull request 228 gives the job "Run the suites that need no image" a step of `main`'s own, "dda_triton suites". It runs in the job's virtual environment, loads the conftest files, and has four packages in the list of that environment. Pull request 229 changes one test file of the llama.cpp runtime. `main` at `faae168d` was merged into the branch at `02510109`, which gave `a1c7d6a0`. `main` had changed seven files: four under `.github/`, which this change changes too, and three test files, none of them a file of this change. Git reported five conflicts, each in a comment. Two are at the head of the workflow file, in the two sentences that list the job's suites. Three are in `requirements-test-venv.txt`: in the sentence that lists the steps of the virtual environment, and at two places where each side had put a note on a package of its own step. The sentences now name the suites and the steps of both sides, in the order of the job's steps, and the notes of both sides stand. No step and no package line was in conflict. Two comments that count the steps of the virtual environment merged without a conflict and were then wrong: each side had changed three to four, for its own step, and five steps run there. The next commit, `72a0a235`, writes five (design 24). On a development machine, on the tree of that commit:

| Check | Result |
|---|---|
| The two lists of the job's packages | 39 package lines: the 37 of `main` at `main`'s versions, SQLAlchemy 2.0.21 and `greenlet` 3.5.6 |
| Every step of the job "Run the suites that need no image", as the workflow file of that tree has them, the install step without its two lines that install into the runner | Each of the 16 steps exits 0, with 2375 tests passed and 37 skipped in its pytest runs and 69 in its bats run. In the install step `pip check` passes for the job's interpreter and for its virtual environment. Five steps run their tests in the virtual environment. Among them, "Workflow clip suites" gives 875 passed and "dda_triton suites" 93 passed, each with the packages of both. 13 of the skipped tests need `jq`, which the job installs and the development machine does not have |

**The second merge of 2026-12-19.** After `13dd5b09` `main` gained pull requests 225, 222, 223, 233, 227 and 235. Pull requests 222 and 223 each put an entry into `edge-cv-portal/CHANGELOG.md` right under "Unreleased", where this change has its own. `main` at `96398ceb` was merged into the branch at `13dd5b09`, which gave `412a460b`. `main` had changed 52 files. One is the change log, which this change changes too, and git reported one conflict in it. Both sides' entries are kept: this change's entry is still the first under "Unreleased", and `main`'s two entries follow it, each as `main` has it. No other file of this change was changed on `main`. Of `main`'s other files seven are under `src/` and twelve under `test/`, three of them in `src/backend/workflow_engine/`, the package of this change's backend code. On a development machine, on the tree of the merge commit:

| Check | Result |
|---|---|
| The change log | `main`'s file with the nine lines of this change's entry right under "Unreleased", and no other difference |
| Every step of the job "Run the suites that need no image", as the workflow file of that tree has them, the install step without its two lines that install into the runner | Each of the 16 steps exits 0, with 2440 tests passed and 37 skipped in its pytest runs and 77 in its bats run. In the install step `pip check` passes for the job's interpreter and for its virtual environment. Five steps run their tests in the virtual environment. Among them, "Workflow clip suites" gives 875 passed, on a tree that holds `main`'s changes. 13 of the skipped tests need `jq`, which the job installs and the development machine does not have |

**Not verified at the pull request:**

- A build of the head. The two builds are of `5083f5c2` and of `9868c07b`, so what `main` gained after `7578f24f` was never built together with this change. Of that, the pinned Python packages of the JetPack 6 image and one file of the vLLM runtime reach a JetPack 6 build.
- On a device, with the component 1.0.90: a workflow run, an inference and a new clip, because the device was only read after the version change; the upload, which stayed off, so the S3 client of 1.0.90 made no call from a device; the table with the Cloud column, which shows only while the device uploads; a click on each of the 192 Download links in the WebKit build of the test, where 144 were measured and not clicked. When the pull request was opened, 1.0.90 had not been checked on a device at all.
- The repository's checks at the head that follows the second merge of 2026-12-19, when this record was written. They run at every new head of the pull request, and the pull request has their results. At `8846b19b`, the head that followed the merge of 2026-12-18, and at `13dd5b09`, the head that followed the first merge of 2026-12-19, each of the seven checks succeeded.
- After the two merges of 2026-12-19, the steps of the job's virtual environment in the environment of `main`'s lists beside the merged one, test by test. Each rehearsal ran each step once, in the merged environment.
- After the second merge of 2026-12-19, the suites of "Results of the follow-up" on the merged tree, as they were run after the merge of 2026-12-17. `main` changed three files of `src/backend/workflow_engine/` and one test file of the engine, none of them a file of this change. On the merged tree the job's rehearsal ran the seven backend test files of this change, and not the engine suite, the real application or the device web UI's suites.
- What Dependabot does with its entry for SQLAlchemy. It reads its configuration from `main`.
- Any variant other than JetPack 6.

## Task Dependency Graph

```json
{
  "waves": [
    { "wave": 1, "tasks": ["1"], "description": "Backend: the clip store with record validation, and its tests." },
    { "wave": 2, "tasks": ["2", "3"], "description": "Backend: the media response with byte ranges, and the bound. Both build on the store and not on each other." },
    { "wave": 3, "tasks": ["4"], "description": "Backend: the two routes and the start-up wiring, with their tests." },
    { "wave": 4, "tasks": ["5"], "description": "Checkpoint: the new tests under both framework generations, the engine suite, the build gate's suites." },
    { "wave": 5, "tasks": ["6"], "description": "Device web UI: the API client and the pure helpers." },
    { "wave": 6, "tasks": ["7"], "description": "Device web UI: the Clips section on the deployed workflow's page." },
    { "wave": 7, "tasks": ["8", "9"], "description": "Checkpoint: the UI's tests, types, lint and production build. Documentation." },
    { "wave": 8, "tasks": ["10"], "description": "Integration on a development machine: protocol over HTTP, scripted browser, cost guard, publisher rehearsal." },
    { "wave": 9, "tasks": ["16"], "description": "The clip uploader (Part B), by the owner's decision on Q1: 16.1 to 16.5 on a development machine, so that the pushed ref holds it. 16.6, its upload test on a device, is a USER ACTION after task 13." },
    { "wave": 10, "tasks": ["11"], "description": "Checkpoint before anything leaves the development machine: the specification against what was built, the public-branch rules, the review." },
    { "wave": 11, "tasks": ["12"], "description": "USER ACTION, on the owner's go-ahead: push the branch without a pull request and build the JetPack 6 component from it." },
    { "wave": 12, "tasks": ["13"], "description": "USER ACTION: on a JetPack 6 device from that build, published clips are listed, read and played, and what ran before still works." },
    { "wave": 13, "tasks": ["14"], "description": "USER ACTION: clips published while a producer runs, the cost beside a running workflow, the bound over a soak." },
    { "wave": 14, "tasks": ["15"], "description": "USER ACTION: the device's end state, and the results recorded here." },
    { "wave": 15, "tasks": ["18"], "description": "Follow-up before the pull request, on a development machine: the kinds of the Clips section by their names and its Actions column in view in a narrow window, with their tests, documents and checks." },
    { "wave": 16, "tasks": ["17"], "description": "At the pull request, not before task 13 has passed: the change log entry, the backend tests in a check of the repository, the other variants as the owner decides on Q4, the repository's checks." }
  ]
}
```

## Tasks

- [x] 1. Backend: the clip store
  - [x] 1.1 Add the package `src/backend/workflow_engine/clips/` with `__init__.py` and `store.py` (design 4.1)
    - `is_clip_id`, `is_folder_name` and `parse_record`, which returns the record reduced to the fields of Requirement 2.1 or a reason code and never raises.
    - The dataclasses `Clip`, `Stray`, `FolderView`, `RootView`, `OpenMedia`, and `ClipStore` with `ensure_root`, `root_view`, `view`, `open_media`, `remove_clip`, `remove_stray`, `remove_folder_if_empty`; `get_store` and `set_store`.
    - Every open goes through directory descriptors with `O_NOFOLLOW`, and the regular-file and single-link checks are made on the descriptor that is then read.
    - The record cache is keyed by `(st_ino, st_mtime_ns, st_size)`; one WARNING per version of a bad record.
    - Standard library only. The repository's licence header.
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.6, 1.7, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.7, 5.1, 5.2, 5.3, 5.5_
  - [x] 1.2 `test/backend-test/workflow_engine/test_clip_record.py`
    - One case per field rule and reason code of `parse_record`.
    - **Feature: deployed-workflow-clip-playback, Property 4: Record validation is total**
    - **Validates: Requirements 2.1, 2.2, 2.3, 5.5**
    - Done: 228 tests.
    - _Requirements: 2.1, 2.2, 2.3, 2.5, 5.5_
  - [x] 1.3 `test/backend-test/workflow_engine/test_clip_store.py`
    - `view`: order, `skipped`, strays; the publishing sequence step by step; the cache, by counting reads.
    - A linked folder, a linked record, a linked media file, a hard-linked media file, a FIFO and a directory named like a clip; `open_media`; removal.
    - **Feature: deployed-workflow-clip-playback, Property 1: The list equals the folder**
    - **Validates: Requirements 2.3, 2.4, 3.1, 3.5**
    - Done: 148 tests, with the upload state of task 16.2.
    - _Requirements: 1.3, 1.4, 2.4, 3.1, 3.5, 3.6, 3.7, 5.2, 5.3_

- [x] 2. Backend: the media response
  - [x] 2.1 Add `src/backend/workflow_engine/clips/media.py` (design 4.2)
    - `parse_range`, `media_response`, `active_streams`, and `_ClipStream` on `StreamingResponse`, which reads with `os.pread` on a worker thread in pieces of at most 262,144 bytes and gives the descriptor and the stream slot back exactly once.
    - 416 and 503 are returned, not raised: the application's handler for `HTTPException` drops an exception's headers.
    - The framework's file response is not used.
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.8, 4.9, 4.10, 5.6, 11.1_
  - [x] 2.2 `test/backend-test/workflow_engine/test_clip_media.py`
    - `parse_range` by table; `media_response` through the test client: 200, 206, 416, `If-Range`, `download`, the headers; a whole read with the record's SHA-256; parts joined; an abandoned read closes the file; the 17th answer gets 503; a response that is never called is cleaned up.
    - **Feature: deployed-workflow-clip-playback, Property 2: Range arithmetic**
    - **Validates: Requirements 4.2, 4.3, 4.4**
    - **Feature: deployed-workflow-clip-playback, Property 6: Nothing leaks**
    - **Validates: Requirements 4.9, 4.10**
    - Done: 102 tests.
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.9, 4.10, 13.1_

- [x] 3. Backend: the bound on the clip folder
  - [x] 3.1 Add `src/backend/workflow_engine/clips/retention.py` (design 4.3)
    - `retention_bytes_from`, which accepts an int, a whole float or a string of digits within the range and gives the default for anything else; `SweepResult`; `ClipRetention` with `on_configuration`, `sweep_once`, `usage`, `start`, `stop`.
    - The first pass waits for the configuration, 60 s at most. A pass every 60 s. Strays go after 900 s without a change of content or of directory entry.
    - Every removal is contained; the loop catches everything else.
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8, 7.9, 7.10, 11.4_
  - [x] 3.2 `test/backend-test/workflow_engine/test_clip_retention.py`
    - The setting, value by value; the wait for the configuration; the order of removal; the ceiling of 2,000; strays by content time and by inode change time; a clip removed while a descriptor is open; a failing removal; `usage`. All on a fake clock.
    - **Feature: deployed-workflow-clip-playback, Property 5: The bound**
    - **Validates: Requirements 7.1, 7.5, 7.6, 7.7**
    - Done: 82 tests, with the upload state of task 16.2.
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8, 7.9_

- [x] 4. Backend: the routes and the start-up wiring
  - [x] 4.1 Add `GET /workflows/registrations/{registration_id}/clips` to `src/backend/workflow_engine/api.py`, after the executions route (design 4.4)
    - `CLIPS_LIMIT_MIN`, `CLIPS_LIMIT_MAX`, `CLIPS_LIMIT_DEFAULT`, `clip_to_dict`, `list_registration_clips`. The limit is clamped as the executions route clamps its own.
    - The workflow id that becomes a path component is the registration row's.
    - A store that raises gives an empty list, and a housekeeping that raises gives `storage: null`: never a 500.
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.8, 5.1, 6.1, 10.4_
  - [x] 4.2 Add `GET /workflows/registrations/{registration_id}/clips/{clip_id}/media` to `src/backend/endpoints/download_file.py`, after the node-image route (design 4.4)
    - On `unauthenticated_router`, with `validate_token_in_query_param(token)` as its first statement. One 404 message for an unknown registration, a bad clip id and a clip that is not published.
    - The route closes its database session before the answer starts, so that an answer in flight holds no connection of the pool.
    - `src/backend/app.py` does not change: both routers are registered there already.
    - _Requirements: 4.7, 4.11, 4.12, 5.1, 5.4, 6.2, 6.3_
  - [x] 4.3 Start the clip folder's housekeeping in `src/backend/workflow_engine/runtime.py` (design 4.5)
    - `_start_clip_folder`, `clip_storage`, and one contained block in `start_workflow_engine` after the configuration poller's block.
    - _Requirements: 1.2, 7.3, 7.4, 11.2, 11.3_
  - [x] 4.4 `test/backend-test/workflow_engine/test_clip_routes.py`
    - The list route in an application with the engine's router, as `test_workflow_engine_api.py` builds it.
    - The media route lifted from `download_file.py` with `ast`, as `test_overlay_image_serving.py` does, against the real `authorize_credential`: open access, sign-in on without a token, sign-in on with a valid token.
    - Requests for another workflow's clip, `..`, encoded separators and NUL, with a record of every `os.open`.
    - Answers that are returned and not yet sent hold no database connection.
    - **Feature: deployed-workflow-clip-playback, Property 3: Containment**
    - **Validates: Requirements 5.1, 5.2, 5.3, 5.4**
    - Done: 91 tests, with the `upload` field of task 16.2.
    - _Requirements: 3.1, 3.2, 3.3, 3.5, 4.7, 4.11, 4.12, 5.1, 5.4, 6.1, 6.2, 10.4, 13.1_
  - [x] 4.5 `test/backend-test/workflow_engine/test_clip_engine_wiring.py`
    - `_start_clip_folder` with a fake poller and a temporary root; `clip_storage` without a retention; that `store.py`, `media.py`, `retention.py` and the routes import no uploader.
    - **Feature: deployed-workflow-clip-playback, Property 7: Isolation**
    - **Validates: Requirements 1.2, 7.9, 11.3**
    - Done: 23 tests, with the uploader's start of task 16.2.
    - _Requirements: 1.2, 7.4, 11.2, 11.3_

- [x] 5. Checkpoint: backend
  - The seven new test files, the six of tasks 1 to 4 and `test_clip_uploader.py` of task 16.3, pass under FastAPI 0.109.2 and in the JetPack 6 image, with `HYPOTHESIS_PROFILE=ci`. Done: 875 passed in each.
  - `BACKEND_JP6_PYTEST test/backend-test/workflow_engine` passes: the base's count plus the new tests, 3 skipped. Done: 4356 passed, 3 skipped.
  - In the JetPack 6 image, `test/backend-test/api-endpoints/test_workflows_api.py` and `test_authorize_request.py` pass, and the real application answers the two new routes. Done: 56 passed and the base's one failure; 24 of 24 probe checks, among them the token in the query with sign-in on.
  - The build gate's ten unit-test files, the preservation suite, `GUARD_SUITE`, `GATE_SUITES`, `test/backend-test/test_py310_compat.py` and the three catalog tests of `test/backend-test/mcp_edge` pass. Done: the numbers of "Results on the branch", each equal to the base's.
  - `git diff --stat origin/main -- src/backend/app.py src/docker-compose.yaml src/backend/requirements.txt station_install recipe*.yaml` and the same for every Dockerfile print nothing. Done, by the script of task 11.1.
  - _Requirements: 4.8, 12.1, 12.2, 12.3, 13.1, 13.2, 13.5_

- [x] 6. Device web UI: the API client and the helpers
  - [x] 6.1 Add to `src/frontend/src/api/WorkflowRegistrationAPI.ts` the types `WorkflowClipFile`, `WorkflowClip`, `WorkflowClipList` and the functions `listRegistrationClips` and `registrationClipMediaUrl` (design 5.1)
    - The media address carries `download=true` and `token` as query parameters, built with `URLSearchParams` as `workflowExecutionNodeImageUrl` builds its own.
    - Lines are only added: the file is not Prettier-clean at the base.
    - _Requirements: 9.1, 9.4_
  - [x] 6.2 Add `src/frontend/src/components/deployed-workflow/clips.ts` (design 5.2)
    - `facesMark`, `facesIndicator`, `formatClipLength`, `formatClipBytes`, `clipLabel`, `clipVersion`, `flaggedText`, `clipKinds`, `filterClips`, `clipMatchesText`. No React import.
    - _Requirements: 8.2, 8.4, 10.1_
  - [x] 6.3 `src/frontend/src/components/deployed-workflow/clips.test.ts`
    - Every helper; the three faces marks; lengths and sizes at their edges.
    - Done: 57 tests, with the upload states of task 16.2.
    - _Requirements: 8.2, 10.1, 13.3_

- [x] 7. Device web UI: the Clips section
  - [x] 7.1 Add `src/frontend/src/components/deployed-workflow/details/ClipsPanel.tsx` (design 5.3)
    - `ClipsPanel` runs the query every 10 s and renders nothing without data, also when the request throws. `ClipsSection` holds the selection and the filters and reads the token. `ClipPlayer` renders the one `video` element, keyed by the clip id, with the two messages for an error.
    - The clip is started by `play()` once its metadata has loaded, not by the `autoplay` attribute, and the page moves so that the picture is in view (design 5.3, 16).
    - The table: the nine columns, ten rows a page, the text, kind and faces filters, sorting by Started, Length and Size.
    - Every string of a record is rendered as text.
    - _Requirements: 5.5, 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 10.1, 10.2, 10.3_
  - [x] 7.2 Render `<ClipsPanel registrationId={registrationId} />` in `DeployedWorkflowDetails.tsx`, between the continuous status panel and the Executions table (design 5.4)
    - One import and one element. Nothing else in the file changes.
    - _Requirements: 8.1, 12.1_
  - [x] 7.3 `details/ClipsPanel.test.tsx` and `details/DeployedWorkflowDetails.clips.test.tsx`
    - Nothing rendered without data and with an empty list; each column; the counter and the description with and without `usedBytes`; the three filters; ten rows a page; a selection renders one `video` with the expected address, without a token, with the token of the token sign-in and with the local login's; another selection replaces it; Close removes it; the download links carry `download=true`; `onError` shows each of the two messages in place of the element; the poll interval.
    - The section sits between the continuous panel and the Executions table when the list has clips, and is absent when it has none.
    - jsdom does not play media, so the test of the start replaces `play` with a mock and checks that it is called when the metadata has loaded.
    - Done: 48 and 5 tests, with the Cloud column of task 16.2.
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 9.1, 9.2, 9.4, 9.5, 10.2, 10.3, 13.3_

- [x] 8. Checkpoint: device web UI
  - `DEVICE_FRONTEND_TEST` passes for the three new files and for the whole suite. Done: 110 tests in 3 suites; 55 suites, 511 tests passed, 1 skipped, none failed.
  - The five existing test files of the page and `deployedWorkflowSurface.exploration.test.tsx` are unchanged against `origin/main`. Done.
  - In `src/frontend`: `npx tsc --noEmit -p tsconfig.json` is clean, and `npx eslint --max-warnings 0` is clean on the new and the changed files. Done, and Prettier 3 is clean on the new files.
  - `DEVICE_FRONTEND_BUILD` compiles. `src/frontend/package.json` and `package-lock.json` are unchanged. Done.
  - _Requirements: 12.1, 12.2, 13.3, 13.5_

- [x] 9. Documentation
  - [x] 9.1 Add `docs/workflow-clips.md`: the publishing contract, the record, who may write and how a publisher in a container is given the group, the bound and how to change it, what LocalServer removes, and that on a device with open access anyone who reaches the device API can list and play clips.
    - _Requirements: 1.5, 6.4, 14.2_
  - [x] 9.2 Section 22.7 of `docs/user-guide/22-device-web-ui.md`: the Clips section, the faces mark, the bound and the two routes.
    - _Requirements: 14.1_

- [x] 10. Integration on a development machine
  - [x] 10.1 The protocol over HTTP, under both framework generations
    - A stand-in device API with the middleware stack and the exception handlers of `src/backend/app.py`, the engine's router and the shipped media route.
    - Clips of the first producer in a clip folder: every picture size, frame rate and kind it made, with the face blur on, off and not stated.
    - The list equals the folder; a whole read has the record's SHA-256; the range forms, 416, `If-Range`, the download header; the parts joined equal the file; the requests for what is not a clip answer 404; 40 abandoned reads leave no file open; the 17th answer gets 503, and the list route beside 16 answers in flight answers 200.
    - Done: 32 of 32 checks over 50 clips, under FastAPI 0.109.2 with Starlette 0.36.3 and under FastAPI 0.162.5 with Starlette 1.7.0.
    - _Requirements: 3.1, 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.8, 4.9, 4.10, 4.12, 5.4, 13.1, 13.2_
  - [x] 10.2 A browser driven by a script, through the built UI and the routes
    - Chromium, Firefox and WebKit open the deployed workflow's page, find the Clips section, choose a clip and assert Requirement 13.4. The script also seeks back to 10 % and plays on, reads the faces marks, saves a clip through the download link, and opens the page of a workflow without clips.
    - The answers to the media requests are judged by the device API's own count of them. The WebKit build of the test makes one request that gets no HTTP answer before its reads, and the script lists it apart.
    - It keeps screenshots, and a recording of one run in Chromium is made for the owner.
    - Done: 69 of 69 checks in Chromium 153, Firefox 155 and WebKit 26.6 on the JetPack 6 image's generation, and 24 of 24 in Chromium on FastAPI 0.109.2. In each engine 14 clips play and are sought in: every combination of picture size, frame rate and kind, the largest clip, and the clip whose faces mark is not stated. Chromium and Firefox save a clip with the SHA-256 of its record. The WebKit build of the test opens the clip instead, which is not a pass mark there (design 16).
    - _Requirements: 8.1, 9.1, 9.4, 9.6, 10.2, 13.4_
  - [x] 10.3 Cost guard
    - One, four and sixteen readers of a 30 MB clip against the stand-in: the event loop's delay, the health route's p95, a stand-in thread's rate, a client that stops reading. A guard against a regression, not a pass mark.
    - Done: 5 of 5 pass marks under each generation. One reader gets 163 MB/s under FastAPI 0.109.2 and 126 MB/s in the JetPack 6 image, with the stand-in thread at 0.96 and 0.95 of its idle rate. With sixteen readers it is at 0.84 and 0.86. A client that stops reading makes the backend read 9.7 MB of the 30.2 MB clip, and after 40 abandoned reads the process holds as many open files as before.
    - _Requirements: 4.9, 11.1_
  - [x] 10.4 Publisher rehearsal
    - The first producer publishes into a clip root that LocalServer's own code created, as a user that is not root and has the group. The list holds every clip it wrote, and each clip read over HTTP has the bytes the producer wrote. Owner and mode are then reset as the component's start script resets them, and the producer publishes again.
    - Done: 33 of 33 checks. The helper published 12 clips over two starts and the session tool 12 more. Every clip read over HTTP has the bytes that were written. Chromium, Firefox and WebKit then play the clip that was published last, through the Clips section of the branch's UI: 15 of 15 checks in each.
    - _Requirements: 1.2, 1.4, 1.5, 3.6_

- [x] 11. Checkpoint before anything leaves the development machine
  - [x] 11.1 The scripts
    - A script compares the specification with what was built: the files of design 14, new, changed and not changed, against `git diff --name-status origin/main...HEAD`; the names of the design's signature blocks against the code; every acceptance criterion against a ticked task, apart from the two that only a device can show (11.5 and 12.6); every test file of design 12, and a tagged test for each of the eight properties; that the uploader imports the cloud client only where it uploads, and that Part A's modules do not import the uploader.
    - A script scans the branch's added lines, file names and commit messages: no footage, clip or model file, and no device name, account id, address, bucket name or user name of a lab.
    - `python3 .github/scripts/check_windows_paths.py` passes.
    - Done: the specification check passes 18 of 18. The scan finds no identifier in the lines, the file names and the commit messages that the branch adds, its control finds 6 of 6 made-up identifiers, no added file is of a media or model type, and the largest added file is the design, about 130 KB. The tracked-paths check passes.
    - _Requirements: 12.2, 12.4, 12.5, 13.5_
  - [x] 11.2 The change is reviewed, and the review's verdict goes to the owner with the request for the go-ahead.
    - Done: the review approved the change in its third pass, on 2026-12-13, with no finding open. Its verdict went to the owner with the request, and the owner agreed the same day.
    - _Requirements: 12.6_

- [x] 12. USER ACTION, on the owner's go-ahead: push and build
  - Pre-build checks of `.kiro/steering/builds.md`: no build running, no Portal deploy in flight, no `cdk.out`, `GUARD_SUITE` and the preservation suite green on the head that is built. No preservation-tracked file changes, so no baseline changes.
  - Push the branch without force and without a pull request.
  - One Build Fleet build of the pushed commit for the JetPack 6 variant, submitted with the commit's 40-character SHA as its ref. It becomes the variant's newest version.
  - The build was made from the pushed commit: the job's source ref, and the SHA its log names.
  - Done on 2026-12-13:
    - Every pre-build check passed on the head. The branch was pushed at `5083f5c2`, and no workflow of the repository ran on the push.
    - One job built that commit in 32 minutes, at the first try, and published version 1.0.87 as the variant's newest.
    - The job's source ref, the build agent's log and its build event carry the commit's SHA. The published backend image's layers of `workflow_engine` and `endpoints` hold the commit's files with equal SHA-256, and the component's artifact holds its host scripts.
    - In the image: 139 backend unit tests passed; the stream camera components gate passed with 22 tests, which the development machine could not run; the preservation suite passed with 174 and 13 skipped; the other security suites passed with 11, 8, 24, 20, 19 and 17 tests.
    - The build server's layer cache ended before the image's package installs, so they ran again. Against the image of 1.0.85, 28 Python packages and 32 Debian packages have another version, and none is added or removed. No file of this branch changes them.
  - _Requirements: 12.6_

- [x] 13. USER ACTION: playback on a JetPack 6 device, from the built component
  - A deployment revision that changes the LocalServer version only. LocalServer comes up healthy; if it does not, or something that worked before does not, the version that ran before is restored.
  - `/aws_dda/clips` exists, owned by `dda_admin_user:dda_admin_group` with mode 770.
  - Clips of the first producer are published by a process that is not root and has the group. The number listed equals the number published; every clip read over HTTP has the SHA-256 of its record; every faces mark equals its record.
  - The files of this change in the running backend container equal the commit's.
  - The protocol script of 10.1 passes against the device, and the browser script of 10.2 plays a clip from the device.
  - What ran on the device before still works: its registrations, models and components read as before, and the backend's restart count is unchanged over 30 minutes.
  - The upload is not configured on the device, and the backend has started no uploader thread and has not imported the cloud client for it.
  - Not checked unless sign-in is switched on for the check: the token path of the media route on a device.
  - Done on 2026-12-13, from version 1.0.85 to 1.0.87:
    - The revision changed the LocalServer version only. The device was healthy on 1.0.87 408 s after the deployment was created. The backend did not answer for 13 s and the device web UI for 7 s, and the three models were ready again by themselves after 2 min 47 s. No restore was needed: 27 of 27 checks.
    - `/aws_dda/clips` was there with that owner and mode.
    - The first producer's session tool published 123 clips, 1.81 GB, as a user that is not root and has the group. The list has 123 and skips none, every whole read has the SHA-256 of its record, and every faces mark equals its record: 13 of 13 checks. Nine clips, one per kind and picture size, were decoded on the device and have the frame counts of their records.
    - The eight backend files of this change in the running container have the SHA-256 of the commit's files, and the web UI the device serves is the bundle of the published image.
    - The protocol script passes 17 of 17 checks against the device for a 30 MB clip. Three of its cases were not run there, because they write into the clip folder or need the stand-in's probe. Chromium 153, Firefox 155 and WebKit 26.6 each play three clips from the device's own web UI and seek in them: 72 of 72 checks.
    - The registrations, models and components read as before the change. The backend's container kept its start time and its restart count of 0 in 80 samples, one a minute. A manual run of an earlier workflow ended after the change as it ended before it.
    - The upload was not configured, no entry of the list carried an upload state, and the backend logged no line of the uploader. Whether an uploader thread ran or the cloud client was imported was not looked at inside the device's backend process: the test of task 16.3 shows that on a development machine.
    - Sign-in was not switched on, so the token path of the media route was not checked on the device.
  - _Requirements: 1.2, 1.5, 3.1, 4.1, 4.2, 9.1, 9.6, 10.2, 12.1, 12.6_

- [x] 14. USER ACTION: new clips, the cost and the bound, on the same device
  - With a workflow and its producer running, every clip the producer finishes is listed with equal bytes, and its row appears on the open page without a reload.
  - Requirement 11.5: ten whole reads of a 30 MB clip in a row do not lower the workflow's run rate by more than 10 %, and the backend does not restart. The minute that holds the reads is compared with the minute before, because ten local reads take only a few seconds.
  - The bound over a 30-minute soak, with `workflowClips.retentionBytes` merged to a low value for its length and reset afterwards: the bytes in use stay within the bound after each pass, the clips removed are the oldest, the change needs no restart. The record says in which form the nucleus handed the number over.
  - Done on 2026-12-13, with the workflow at about 2.5 runs a second:
    - Three producer runs published 6, 18 and 45 clips, the last over 30 minutes of runs. Each clip is listed with the bytes the producer wrote, 0.1 to 4.8 s after its file was finished. On a page left open in Chromium, Firefox and WebKit during the first run, each of its six new rows appeared 1.3 to 10.2 s after its `publishedAt`, without a reload, and the clip played: 36 of 36 checks.
    - Requirement 11.5: in three rounds the minute with the ten reads had 100.0 %, 99.9 % and 100.5 % of the runs of the minute before, at about 150 runs a minute. The ten reads took about 1 s. The backend did not restart: 8 of 8 checks.
    - The bound: `retentionBytes` was merged to 2,480,592,067, the bytes in use plus 400 MiB, for 67.5 minutes. The list showed the value 12 s after the revision was created, without a restart. The bytes in use were at most the bound in each of the 555 samples after the first pass that reached it, and between two passes the bytes on disk were at most 54 MiB above it. The 89 clips that were removed were the oldest, and a removed clip answers 404: 11 of 11 checks.
    - The nucleus handed the number over as a float with a whole value, `2.480592067E9`. After the reset the bound read 8,589,934,592 again, and the removed clips were published again.
  - _Requirements: 3.6, 7.1, 7.2, 7.3, 7.5, 8.5, 11.5_

- [x] 15. USER ACTION: the end state, and the record
  - The device is left in the state the owner agreed to, with the way back to the earlier LocalServer version written down.
  - The results of tasks 12 to 14 and 16.6 are recorded here, with the build's version and without a device name, account or address.
  - Done on 2026-12-13:
    - The device keeps version 1.0.87, the published clips and the producer's files. The workflow stays deployed and paused, and its stream and the producer are stopped. 192 clips are listed, and each whole read has the SHA-256 of its record.
    - What that state costs the device: LocalServer tries the stream's address every 30 s, which is 2,851 worker starts a day, with the backend at 1 % of one processor core, and it keeps the workflow's newest 200 runs in memory, 203 MB. The backend's processes and threads did not grow over the ten minutes that were watched, and no run was added to memory after the pause.
    - The way back is a deployment document with the components of the revision in force and LocalServer 1.0.85. It was checked and not deployed: 1.0.85 is still published with its images, and the components that depend on LocalServer accept it. On 1.0.85 the clip folder stays, and nothing lists or bounds it.
    - The results are under tasks 12 to 14 and 16.6 and in "Results on a device". The commit that records them changes this file only: the component 1.0.87 was built from the commit before it.
  - _Requirements: 12.5, 12.6_

- [x] 16. The clip uploader (Part B), built by the owner's decision on Q1
  - [x] 16.1 `src/backend/workflow_engine/clips/uploader.py` (design 6)
    - `parse_upload_section` and `UploadConfig`: the `upload` object of `workflowClips`. Off without a word while the section is absent or `enabled` is false. Off with one WARNING per distinct problem, which names the key, for anything that is not valid, a key the section does not know included.
    - `ClipUploadReconciler`, a second listener of the configuration poller: it starts, replaces or stops the one `ClipUploader` without a restart, and nothing is uploaded without the device's thing name.
    - `ClipUploader`, one daemon thread: the newest selected clip first, one object at a time; the SHA-256 of the media before it is sent; the media in parts of 8 MiB by the managed transfer without threads, then the record with `deviceId` and `uploadedAt`; three tries of an object and a round every 15 minutes; with `maxBytesPerSecond`, a wait after each clip until its bytes are within the limit, counted with the nine tenths of the limit that the transfer is given; a summary line every 10 minutes.
    - The expected bucket owner on every request, the transfer's own abort included. The stored reason of a failure is S3's error code with the operation, never the message.
    - `boto3` is imported by the two default factories, so at the first upload.
    - _Requirements: 15.1, 15.2, 16.1, 16.2, 16.3, 16.4, 17.1, 17.2, 17.3, 17.4, 17.6, 17.7, 19.1, 19.2, 19.3_
  - [x] 16.2 The additions to Part A's files
    - `store.py`: the upload state `<clip id>.upload.json` (`dda.clip.upload.v1`) is a part of its published clip, counts with it and is removed with it; `write_upload_state` is the one function that writes under the clip root. `retention.py`: one line that counts the state.
    - `api.py`: `upload` in the list's entries while the uploader is configured, never the bucket or a key; a failing uploader leaves the list as without one.
    - `runtime.py`: `_start_clip_upload`, a contained step after the housekeeping has started, and `clip_uploads` for the list route.
    - The device web UI: `WorkflowClipUpload`, the helpers `clipsCarryUpload`, `uploadIndicator` and `uploadReasonText`, the Cloud column beside Faces with the reason under the state, the state among the player's details, a sentence in the description, and a sticky Actions column while the Cloud column shows.
    - _Requirements: 15.3, 17.5, 18.1, 18.2, 18.3_
  - [x] 16.3 Tests with a stand-in for S3
    - `test/backend-test/workflow_engine/test_clip_uploader.py`: the section, key by key; the selection; the keys; the worker with a clock of its own: media then record, newest first, one object at a time, parts of at most 8 MiB, no descriptor left open; the wait between clips under a limit; what is not uploaded; three tries with their waits and the later rounds; every state of an upload state; the reasons; the two default factories against modules that stand in for `boto3`; stopping; the summary; the reconciler with real threads; and, in a process of its own, that nothing is started, sent, written or imported while the section is absent, off or not valid.
    - **Feature: deployed-workflow-clip-playback, Property 8: Upload keys stay under the device's prefix**
    - **Validates: Requirements 16.1, 19.2**
    - Additions to `test_clip_store.py`, `test_clip_retention.py`, `test_clip_routes.py` and `test_clip_engine_wiring.py`, and to `clips.test.ts` and `details/ClipsPanel.test.tsx`.
    - Done: 201 tests in `test_clip_uploader.py`. The counts of the other files are under tasks 1 to 7, and the runs under tasks 5 and 8.
    - _Requirements: 13.6, 15.1, 15.2, 15.3, 16.1, 16.2, 16.3, 16.4, 17.1, 17.2, 17.3, 17.5, 17.6, 17.7, 18.1, 18.2, 18.3, 19.1, 19.2, 19.3_
  - [x] 16.4 Documentation
    - `docs/workflow-clips.md`, section "Uploading clips": that an upload puts footage of people into the cloud, with its controls; how to turn it on, key by key; the two objects of a clip and their keys; the upload state; what the upload needs from the account. Section 22.7 of the user guide: the Cloud column.
    - _Requirements: 19.4, 19.5_
  - [x] 16.5 Integration on a development machine
    - The protocol of 10.1 with the uploader switched on in the stand-in device API, against a stand-in for the cloud that refuses one clip: every check of Part A again, and the list carries each clip's `upload` and names no bucket and no key. Done: 36 of 36 checks under each framework generation.
    - The shipped uploader, with its own client factory and transfer settings, inside a backend image without a network, against a stand-in for S3 on the loopback address, over HTTPS as a device speaks to S3 and over HTTP, in the JetPack 6, 5 and 7 backend images. Done: 41 of 41 checks in each image over each transport. 51 clips of the first producer, 332 MB, arrived with the SHA-256 of their records, 7 of them in parts of at most 8 MiB; every request was signed and carried the expected owner; at most one request was in flight; an upload of 96 MiB held 10.6 to 11.2 MiB; switched off in flight, the worker ended after 3.9 to 4.3 s and the upload in parts was aborted; a refused upload left `pending` with S3's code.
    - The bandwidth limit (17.4), in that check and in a check of its own, in the same images over both transports. Done: under 4 MiB/s, from a first-stage clip's first byte until the next clip began, 3.45 to 3.60 MiB/s. In backlogs of files of 200 KiB, 430 KiB, 1 MiB and 2 MiB under 1 MiB/s and under 65,536 B/s, from a clip to the next at most 0.8999 of the limit in each of 96 backlogs, and 0.875 to 0.900 of it over a backlog. The same backlogs at the head of revision 3, before the worker's wait between clips: up to 1451 times the limit over HTTPS and 506 times over HTTP. The bytes of an object leave in pieces, 1 MiB over HTTPS, and an object of less than 1.25 MiB in one go: 4 of 4 checks in each of the six runs. A request of 1 MiB that the client repeated by itself stayed within the limit, and one of 200 KiB arrived 124 to 174 KiB beyond it. With a real worker thread the wait between two clips is in force, and switched off during it the worker ended after 0.005 s: 5 of 5 checks in each of the six runs. The check with which the review measured the limit, unchanged: none of its 9 backlogs above it.
    - The same check beside a thread that stands in for the engine's Python work: while 433 MB were uploaded without a limit, at 53 to 83 MB/s, that thread kept 0.82 to 0.96 of its rate at rest. A guard, not a pass mark.
    - The scripted browser of 10.2 with the uploader on: the Cloud column beside Faces, each clip's state and reason as the list gives them, no state word broken, the Download links in view. Done: 75 of 75 checks in Chromium, Firefox and WebKit.
    - The cost guard of 10.3 with the uploader configured and at rest. Done: 5 of 5 pass marks under each generation, with the figures of 10.3 within a few percent: one reader 158 and 126 MB/s, the stand-in thread at 0.96 and 0.96.
    - _Requirements: 15.1, 15.2, 15.3, 16.1, 16.2, 16.4, 17.1, 17.4, 17.6, 18.2, 18.3, 19.3_
  - [x] 16.6 USER ACTION, after task 13: on a device, the upload switched on by a configuration revision for a bounded test, the objects read back with their hashes, and the section reset.
    - This also shows what no test on a development machine can: the device's credentials from the token exchange, the role's grant, the bucket's region and the uplink.
    - Done on 2026-12-13, between two configuration revisions 13.5 minutes apart, with `requireFaceBlur` true and `maxBytesPerSecond` 524,288, into a bucket of the device's account:
      - The 24 clips of the last 24 hours, 252 MB, were uploaded as 48 objects, each at its first try, six of the media objects in four parts each. The older clips read skipped as too old.
      - Read back, every media object has the SHA-256 and the size of the device's record and of the producer's file, and every record object is the device's record with `deviceId` and `uploadedAt`.
      - Over the upload the device's interface sent 470,692 B/s on average, 89.8 % of the limit, and from one clip to the next 467,704 B/s.
      - Neither revision restarted LocalServer. After the reset the list carries no upload state.
      - Shown for that device and bucket: the device's credentials from the token exchange, the role's grant and the uplink. Not shown: a bucket in another region, the grant that the Portal's policy gives by itself, because the device's role allowed more, an upload in parts that has to be aborted, and an upload that fails and is tried again.
    - _Requirements: 15.2, 16.1, 16.2, 19.1, 19.2_

- [ ] 17. At the pull request, not before task 13 has passed
  - The entry in `edge-cv-portal/CHANGELOG.md`, where device features are entered too. It was left out of this branch until then, because the design listed `edge-cv-portal/` as not changed.
    - Done on 2026-12-17: the first entry under "Unreleased", "Added - LocalServer: list and play a deployed workflow's clips on the device". The branch took in `main` first, because `main` had put an entry in the same place. Design 14 now names the file among those changed at the pull request.
    - On 2026-12-19 `main` put two more entries in the same place, and the branch took in `main` again. The entry is still the first under "Unreleased", above `main`'s.
  - The branch's backend tests in a check of the pull request. Until then no workflow of the repository and no step of the image build ran them.
    - Done on 2026-12-17: the step "Workflow clip suites" of the job "Run the suites that need no image" in `.github/workflows/build-gate-suites.yml` runs the seven files (design 12 and 22). On a development machine the step's command gives 875 passed, and each of the job's steps that run there exits 0 ("Results at the pull request").
    - Changed on 2026-12-18, after `main` changed that job: the step runs in the job's virtual environment, and the list of that environment has SQLAlchemy and `greenlet` for it (design 12 and 23).
    - Changed on 2026-12-19, after `main` put a step of its own into that environment: the comments of the workflow file and of the list name the suites, the steps and the packages of both, and two comments count five steps there (design 24).
    - No check runs the three frontend test files: no workflow of the repository runs the device web UI's tests.
  - Builds and device checks of the other variants, as the owner decides on Q4.
    - Open. None was made. The two builds, 1.0.87 and 1.0.90, are of the JetPack 6 variant, and one JetPack 6 device ran both, 1.0.90 after the pull request was opened. The owner decided that the pull request is opened now and not after a later stage. The pull request names the other variants as not verified and leaves a build of them before the merge to the owner.
  - The repository's checks on the pull request: tracked paths, the build gate suites, CodeQL.
    - Done on 2026-12-18 for the head that the pull request was opened with, `55800f9c`: each of the six checks succeeded, the step "Workflow clip suites" with 875 passed, and CodeQL with no new alert in the code that the pull request changes ("Results at the pull request"). The checks run again at every later head of the pull request, and the pull request has their results.
  - _Requirements: 12.6_

- [x] 18. Follow-up before the pull request: two points of the Clips section
  - [x] 18.1 The kinds by their names (design 5.2, 5.3 and 21)
    - `clipKindName` in `clips.ts`, with the four names of Requirement 8.8. A kind without a name is shown as the record has it. `clipKinds` orders the kinds by their names, and `clipMatchesText` looks in the name as well as in the kind.
    - `ClipsPanel.tsx` shows the name in the Kind column, in the choices of the filter by kind and among the player's details.
    - `clips.test.ts` and `details/ClipsPanel.test.tsx`: the four names; a kind without a name in the column, in the filter and in the player; the order of the choices; the text filter by the name and by the kind.
    - A scripted browser reads the Kind column of every row against the kind of the row's record, over three clip folders: the check's folder with a clip of a kind without a name added, the records of the clips that the device of task 13 listed, and the records that the first producer's publisher writes for its clips.
    - Done: 118 tests in the three clip test files (110 before). In Chromium 153, Firefox 155 and WebKit 26.6: 31 of 31 checks over 51 clips, 25 of 25 over 192 and 25 of 25 over 250.
    - The names are a proposal of 2026-12-14, which the owner sees before the branch is pushed again (design 15).
    - Done: the owner saw the four names and agreed to them, and the branch was pushed again on 2026-12-15.
    - _Requirements: 8.2, 8.4, 8.8, 9.3, 13.3_
  - [x] 18.2 The Actions column in view where the table is wider than its place (design 5.3 and 21)
    - `stickyColumns={{ last: 1 }}` on the table, with the Cloud column and without it.
    - A scripted browser opens the page in windows of 1280, 1440 and 1920 px, with nine columns and with ten, and clicks the Download links without scrolling sideways. jsdom lays nothing out, so no unit test sees the column.
    - Done: 15 of 15 checks with nine columns and 24 of 24 with ten, in the same three browsers. At 1280 px the table is 138 to 145 px wider than its place with nine columns and 262 to 270 px with ten, and the Download link of each of the ten rows is in view, is the topmost element at its centre and answers a click. The nine columns still fit at 1440 and at 1920 px, and the ten at 1920 px.
    - Two side measures with nine columns: the page in windows of 1024, 768, 480 and 320 px, and a window made narrower while the page is open, from 1440 to 1280 px, five times in each browser for each of two ways of looking.
    - Done: 21 of 21 and 9 of 9 checks. The column is sticky down to a window of 480 px. In a window of 320 px the table's place is 240 px, narrower than the column and the 148 px that Cloudscape keeps for the other columns, and the links scroll with the table: Requirement 8.9 leaves that case out. After a window is made narrower the column is sticky within 0.1 s in Chromium and Firefox. In the WebKit build of the test it came within 0.3 s while the check asked the page for animation frames, and up to 5.8 s after the change while the check only read the page.
    - _Requirements: 8.9, 9.4_
  - [x] 18.3 Documentation
    - `docs/workflow-clips.md`: the section Kinds, with the four names and what each kind is for. Section 22.7 of the user guide: what the Kind column shows, and that Actions stays in view in a narrow window.
    - _Requirements: 14.1, 14.2_
  - [x] 18.4 Checkpoint
    - The device web UI's whole suite, types, lint, formatting and production build. The scripted browser of 10.2 and 16.5 again. The backend checks of task 5 again. The specification against the branch, the identifier scan and the tracked-paths check.
    - Done: "Results of the follow-up" has each result.
    - The soak's count of samples in "Results on a device" and in task 14 is now the 555 of the kept output. The text had 550, from before the judgement was made again with five more samples.
    - _Requirements: 12.1, 12.2, 13.3, 13.5_

## Notes

- No preservation-tracked file changes, so no baseline is updated. The build gate still runs, and its suites are replayed before the build (task 12).
- The change adds no dependency, no database migration and no feature floor. A device with an earlier LocalServer has no Clips section and no clip routes. The uploader uses the `boto3` that the backend images already carry.
- The clip folder is keyed by the workflow id, so every version of a workflow shows the same clips, and the clips stay when a version is replaced or the workflow is removed. Only the bound removes them.
- A registration that was removed keeps its page: `GET /workflows/registrations` lists only registered and invalid registrations, but `GET /workflows/registrations/{registration_id}` and the details page answer for any row. The clips of a removed workflow can still be opened by the page's address, not from the list.
- A deployed workflow with a stream camera holds its stream session while it is registered, paused or not (`src/backend/workflow_engine/stream_leases.py`). Playback does not need the stream. Whether a device is left with such a workflow registered, and its stream stopped, is part of the end state of task 15. The device of task 15 was left so, by the owner's choice.
- The token path of the media route is covered by task 4.4 on a development machine, and by the probe of the real application in task 5. On a device it is checked only if sign-in is switched on for the check, and it was not switched on.
- **The upload is off on every device until its configuration turns it on.** A build from this branch uploads nothing by itself. Three of its rules are decisions the owner may want different (design 15): a key the section does not know switches the upload off, `requireFaceBlur` is off by default, and only clips of the last 24 hours are uploaded by default.
- `maxBytesPerSecond` bounds an average, from one clip to the next, and the uploader aims at nine tenths of it. The traffic is not smoothed: an object leaves in pieces of about 1 MiB, each at the speed of the line (requirement 17.4, design 6). This is a fourth decision the owner may want different (design 15).
- Tasks 16.1 to 16.5 use a stand-in for S3. Task 16.6 uploaded 24 clips from a device to a real bucket: it shows the device's credentials, the role's grant and the uplink for that device and that bucket, and nothing about a bucket in another region.
- Task 18 came after the first build and the device check. The component 1.0.87 does not hold it. The component 1.0.90, built on 2026-12-15, does: its web UI image was read and holds the four names and the sticky column. On 2026-12-18 it ran on the device of tasks 13 to 15, and the names and the column were checked there in three browsers ("Results at the pull request"). The owner agreed to the four names of the kinds.
- The head of the pull request is not a commit that was built. The builds are of `5083f5c2` (1.0.87) and of `9868c07b` (1.0.90). After `9868c07b` the branch took in `main` four times more, and gained the change log entry, the step in the repository's checks, the step's change after `main` changed its job, the count of the steps after `main` changed the job again, and this record. None of those commits changes a file under `src/` or `test/` apart from what `main` itself brought.
- Since the pull request the seven backend test files run in a check of the repository, under Python 3.11 with FastAPI 0.109.2. The JetPack 6 generation of the framework is still run by hand, in the JetPack 6 image, and so are the three frontend test files.
- With few jest workers the device web UI's whole suite is not stable on the development machine. With 4 or 8 workers, test files that this change does not touch failed by their one-second waits, other files in each run, before task 18 and after it alike. Task 8 ran the suite with jest's own number of workers, one less than that machine's 48 cores, so that a worker ran one or two of the 55 test files. Task 18 ran it as a process of its own for each test file, four at a time, and every test passes.
- Not verified by this plan: Safari and a browser on a phone; any variant other than JetPack 6 (Q4), apart from the uploader's S3 client, which was run in the JetPack 5 and 7 backend images; the token path of the media route on a device with sign-in on; an upload to a bucket in another region.
