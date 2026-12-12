# Implementation Plan: Clip playback for deployed workflows on the device

## Overview

This plan carries out Part A of `design.md`: LocalServer lists and serves the clips that a producer publishes for a deployed workflow, keeps the clip folder within a bound, and the deployed workflow's page of the device web UI lists and plays them.

Order of work:

1. The backend package `workflow_engine/clips/`: the store, the media response, the bound. Each module comes with its tests.
2. The two routes and the start-up wiring, then a backend checkpoint.
3. The device web UI: the API client and the pure helpers, then the Clips section, then a UI checkpoint.
4. Documentation.
5. Integration on a development machine: the protocol over HTTP under both framework generations, a browser driven by a script, a cost guard, and a rehearsal with the first producer.
6. After the owner's go-ahead: the branch pushed without a pull request, a JetPack 6 build of it, and the check on a device from that build (`.kiro/steering/builds.md`).

Part B, the clip uploader, is task 16. It is not started: it waits for the owner's decision on Q1 of `requirements.md`. Nothing in tasks 1 to 15 depends on it.

**No task is optional.** The tests are part of each task, so the `*` marker of other plans is not used.

**Property tests** use Hypothesis, one tag per property: `**Feature: deployed-workflow-clip-playback, Property N: <title>**`. They set `@settings(deadline=None)` and no example count: the profile of `test/backend-test/workflow_engine/conftest.py` gives 25 examples, and a checkpoint runs them with `HYPOTHESIS_PROFILE=ci`, which gives 100.

**Commits** (Requirement 12.6): the Build Fleet builds from a pushed ref, so the commits on the feature branch come before the device check. Each commit message says what was run and with what result, and what was not yet verified on a device. The change is not proposed for `main` before task 13 has passed.

**Evidence.** Every result named in a checkpoint is the output of a script. The scripts and their outputs are kept in the task folder `.agents/tasks/DefectDetectionApplication-speed-pose-playback-2026-12-12/`, which is not part of the repository.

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
  - **Do not mount the tree at `/repo`.** The repository root has an `__init__.py`, so pytest puts the parent of the mount point first on `sys.path`. With `/repo` that parent is `/`, where the backend image keeps its own copy of the backend, and the tests then import the image's code, not the tree's. A new module fails to import, and a changed one is tested in its old form. `/work/repo` has a parent that holds nothing else.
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
| `src/frontend/src/components/deployed-workflow/details/DeployedWorkflowDetails.exploration.test.tsx`, "renders a "Name" field for any non-empty name (property, 2.4)" | It fails when fast-check draws a name with a leading or trailing space, and passes otherwise. A failure of this test with such a counterexample is the base's failure. |
| `test/backend-test/api-endpoints/test_workflows_api.py::TestWorkflows::test_load_input_image_for_triton` | It fails in the JetPack 6 image on the development machine. |
| The stream camera components gate of `build-custom.sh` | It does not finish in the JetPack 6 image on a machine with 48 CPUs. It is not run there, and runs in the build. |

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
    { "wave": 9, "tasks": ["11"], "description": "Checkpoint before anything leaves the development machine: the specification against what was built, the public-branch rules, the review." },
    { "wave": 10, "tasks": ["12"], "description": "USER ACTION, on the owner's go-ahead: push the branch without a pull request and build the JetPack 6 component from it." },
    { "wave": 11, "tasks": ["13"], "description": "USER ACTION: on a JetPack 6 device from that build, published clips are listed, read and played, and what ran before still works." },
    { "wave": 12, "tasks": ["14"], "description": "USER ACTION: clips published while a producer runs, the cost beside a running workflow, the bound over a soak." },
    { "wave": 13, "tasks": ["15"], "description": "USER ACTION: the device's end state, and the results recorded here." },
    { "wave": 14, "tasks": ["16"], "description": "NOT STARTED, waits for the owner's decision on Q1: the clip uploader (Part B)." },
    { "wave": 15, "tasks": ["17"], "description": "At the pull request, not before task 13 has passed: the change log entry, the other variants as the owner decides on Q4, the repository's checks." }
  ]
}
```

## Tasks

- [ ] 1. Backend: the clip store
  - [ ] 1.1 Add the package `src/backend/workflow_engine/clips/` with `__init__.py` and `store.py` (design 4.1)
    - `is_clip_id`, `is_folder_name` and `parse_record`, which returns the record reduced to the fields of Requirement 2.1 or a reason code and never raises.
    - The dataclasses `Clip`, `Stray`, `FolderView`, `RootView`, `OpenMedia`, and `ClipStore` with `ensure_root`, `root_view`, `view`, `open_media`, `remove_clip`, `remove_stray`, `remove_folder_if_empty`; `get_store` and `set_store`.
    - Every open goes through directory descriptors with `O_NOFOLLOW`, and the regular-file and single-link checks are made on the descriptor that is then read.
    - The record cache is keyed by `(st_ino, st_mtime_ns, st_size)`; one WARNING per version of a bad record.
    - Standard library only. The repository's licence header.
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.6, 1.7, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.7, 5.1, 5.2, 5.3, 5.5_
  - [ ] 1.2 `test/backend-test/workflow_engine/test_clip_record.py`
    - One case per field rule and reason code of `parse_record`.
    - **Feature: deployed-workflow-clip-playback, Property 4: Record validation is total**
    - **Validates: Requirements 2.1, 2.2, 2.3, 5.5**
    - _Requirements: 2.1, 2.2, 2.3, 2.5, 5.5_
  - [ ] 1.3 `test/backend-test/workflow_engine/test_clip_store.py`
    - `view`: order, `skipped`, strays; the publishing sequence step by step; the cache, by counting reads.
    - A linked folder, a linked record, a linked media file, a hard-linked media file, a FIFO and a directory named like a clip; `open_media`; removal.
    - **Feature: deployed-workflow-clip-playback, Property 1: The list equals the folder**
    - **Validates: Requirements 2.3, 2.4, 3.1, 3.5**
    - _Requirements: 1.3, 1.4, 2.4, 3.1, 3.5, 3.6, 3.7, 5.2, 5.3_

- [ ] 2. Backend: the media response
  - [ ] 2.1 Add `src/backend/workflow_engine/clips/media.py` (design 4.2)
    - `parse_range`, `media_response`, `active_streams`, and `_ClipStream` on `StreamingResponse`, which reads with `os.pread` on a worker thread in pieces of at most 262,144 bytes and gives the descriptor and the stream slot back exactly once.
    - 416 and 503 are returned, not raised: the application's handler for `HTTPException` drops an exception's headers.
    - The framework's file response is not used.
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.8, 4.9, 4.10, 5.6, 11.1_
  - [ ] 2.2 `test/backend-test/workflow_engine/test_clip_media.py`
    - `parse_range` by table; `media_response` through the test client: 200, 206, 416, `If-Range`, `download`, the headers; a whole read with the record's SHA-256; parts joined; an abandoned read closes the file; the 17th answer gets 503; a response that is never called is cleaned up.
    - **Feature: deployed-workflow-clip-playback, Property 2: Range arithmetic**
    - **Validates: Requirements 4.2, 4.3, 4.4**
    - **Feature: deployed-workflow-clip-playback, Property 6: Nothing leaks**
    - **Validates: Requirements 4.9, 4.10**
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.9, 4.10, 13.1_

- [ ] 3. Backend: the bound on the clip folder
  - [ ] 3.1 Add `src/backend/workflow_engine/clips/retention.py` (design 4.3)
    - `retention_bytes_from`, which accepts an int, a whole float or a string of digits within the range and gives the default for anything else; `SweepResult`; `ClipRetention` with `on_configuration`, `sweep_once`, `usage`, `start`, `stop`.
    - The first pass waits for the configuration, 60 s at most. A pass every 60 s. Strays go after 900 s without a change of content or of directory entry.
    - Every removal is contained; the loop catches everything else.
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8, 7.9, 7.10, 11.4_
  - [ ] 3.2 `test/backend-test/workflow_engine/test_clip_retention.py`
    - The setting, value by value; the wait for the configuration; the order of removal; the ceiling of 2,000; strays by content time and by inode change time; a clip removed while a descriptor is open; a failing removal; `usage`. All on a fake clock.
    - **Feature: deployed-workflow-clip-playback, Property 5: The bound**
    - **Validates: Requirements 7.1, 7.5, 7.6, 7.7**
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8, 7.9_

- [ ] 4. Backend: the routes and the start-up wiring
  - [ ] 4.1 Add `GET /workflows/registrations/{registration_id}/clips` to `src/backend/workflow_engine/api.py`, after the executions route (design 4.4)
    - `CLIPS_LIMIT_MIN`, `CLIPS_LIMIT_MAX`, `CLIPS_LIMIT_DEFAULT`, `clip_to_dict`, `list_registration_clips`. The limit is clamped as the executions route clamps its own.
    - The workflow id that becomes a path component is the registration row's.
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.8, 5.1, 6.1, 10.4_
  - [ ] 4.2 Add `GET /workflows/registrations/{registration_id}/clips/{clip_id}/media` to `src/backend/endpoints/download_file.py`, after the node-image route (design 4.4)
    - On `unauthenticated_router`, with `validate_token_in_query_param(token)` as its first statement. One 404 message for an unknown registration, a bad clip id and a clip that is not published.
    - `src/backend/app.py` does not change: both routers are registered there already.
    - _Requirements: 4.7, 4.11, 5.1, 5.4, 6.2, 6.3_
  - [ ] 4.3 Start the clip folder's housekeeping in `src/backend/workflow_engine/runtime.py` (design 4.5)
    - `_start_clip_folder`, `clip_storage`, and one contained block in `start_workflow_engine` after the configuration poller's block.
    - _Requirements: 1.2, 7.3, 7.4, 11.2, 11.3_
  - [ ] 4.4 `test/backend-test/workflow_engine/test_clip_routes.py`
    - The list route in an application with the engine's router, as `test_workflow_engine_api.py` builds it.
    - The media route lifted from `download_file.py` with `ast`, as `test_overlay_image_serving.py` does, against the real `authorize_credential`: open access, sign-in on without a token, sign-in on with a valid token.
    - Requests for another workflow's clip, `..`, encoded separators and NUL, with a record of every `os.open`.
    - **Feature: deployed-workflow-clip-playback, Property 3: Containment**
    - **Validates: Requirements 5.1, 5.2, 5.3, 5.4**
    - _Requirements: 3.1, 3.2, 3.3, 3.5, 4.7, 4.11, 5.1, 5.4, 6.1, 6.2, 10.4, 13.1_
  - [ ] 4.5 `test/backend-test/workflow_engine/test_clip_engine_wiring.py`
    - `_start_clip_folder` with a fake poller and a temporary root; `clip_storage` without a retention; that `store.py`, `media.py`, `retention.py` and the routes import no uploader.
    - **Feature: deployed-workflow-clip-playback, Property 7: Isolation**
    - **Validates: Requirements 1.2, 7.9, 11.3**
    - _Requirements: 1.2, 7.4, 11.2, 11.3_

- [ ] 5. Checkpoint: backend
  - The six new test files pass under `BACKEND_HOST_PYTEST` and under `BACKEND_JP6_PYTEST`, with `HYPOTHESIS_PROFILE=ci`.
  - `BACKEND_JP6_PYTEST test/backend-test/workflow_engine` passes: the base's count plus the new tests, 3 skipped.
  - In the JetPack 6 image, `test/backend-test/api-endpoints/test_workflows_api.py` and `test_authorize_request.py` pass, and the real application answers the two new routes.
  - The build gate's ten unit-test files, the preservation suite, `GUARD_SUITE`, `GATE_SUITES`, `test/backend-test/test_py310_compat.py` and the three catalog tests of `test/backend-test/mcp_edge` pass.
  - `git diff --stat origin/main -- src/backend/app.py src/docker-compose.yaml src/backend/requirements.txt station_install recipe*.yaml` and the same for every Dockerfile print nothing.
  - _Requirements: 4.8, 12.1, 12.2, 12.3, 13.1, 13.2, 13.5_

- [ ] 6. Device web UI: the API client and the helpers
  - [ ] 6.1 Add to `src/frontend/src/api/WorkflowRegistrationAPI.ts` the types `WorkflowClipFile`, `WorkflowClip`, `WorkflowClipList` and the functions `listRegistrationClips` and `registrationClipMediaUrl` (design 5.1)
    - The media address carries `download=true` and `token` as query parameters, built with `URLSearchParams` as `workflowExecutionNodeImageUrl` builds its own.
    - _Requirements: 9.1, 9.4_
  - [ ] 6.2 Add `src/frontend/src/components/deployed-workflow/clips.ts` (design 5.2)
    - `facesMark`, `facesIndicator`, `formatClipLength`, `formatClipBytes`, `clipLabel`, `clipVersion`, `flaggedText`, `clipKinds`, `filterClips`, `clipMatchesText`. No React import.
    - _Requirements: 8.2, 8.4, 10.1_
  - [ ] 6.3 `src/frontend/src/components/deployed-workflow/clips.test.ts`
    - Every helper; the three faces marks; lengths and sizes at their edges.
    - _Requirements: 8.2, 10.1, 13.3_

- [ ] 7. Device web UI: the Clips section
  - [ ] 7.1 Add `src/frontend/src/components/deployed-workflow/details/ClipsPanel.tsx` (design 5.3)
    - `ClipsPanel` runs the query every 10 s and renders nothing without data, also when the request throws. `ClipsSection` holds the selection and the filters and reads the token. `ClipPlayer` renders the one `video` element, keyed by the clip id, with the two messages for an error.
    - The table: the nine columns, ten rows a page, the text, kind and faces filters, sorting by Started, Length and Size.
    - Every string of a record is rendered as text.
    - _Requirements: 5.5, 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 10.1, 10.2, 10.3_
  - [ ] 7.2 Render `<ClipsPanel registrationId={registrationId} />` in `DeployedWorkflowDetails.tsx`, between the continuous status panel and the Executions table (design 5.4)
    - One import and one element. Nothing else in the file changes.
    - _Requirements: 8.1, 12.1_
  - [ ] 7.3 `details/ClipsPanel.test.tsx` and `details/DeployedWorkflowDetails.clips.test.tsx`
    - Nothing rendered without data and with an empty list; each column; the counter and the description with and without `usedBytes`; the three filters; ten rows a page; a selection renders one `video` with the expected address, with and without a token; another selection replaces it; Close removes it; the download links carry `download=true`; `onError` shows each of the two messages; the poll interval.
    - The section sits between the continuous panel and the Executions table when the list has clips, and is absent when it has none.
    - No test calls `play()`: jsdom does not play media.
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 9.1, 9.2, 9.4, 9.5, 10.2, 10.3, 13.3_

- [ ] 8. Checkpoint: device web UI
  - `DEVICE_FRONTEND_TEST` passes for the three new files and for the whole suite.
  - The five existing test files of the page and `deployedWorkflowSurface.exploration.test.tsx` are unchanged against `origin/main`.
  - In `src/frontend`: `npx tsc --noEmit -p tsconfig.json` is clean, and `npx eslint --max-warnings 0` is clean on the new and the changed files.
  - `DEVICE_FRONTEND_BUILD` compiles. `src/frontend/package.json` and `package-lock.json` are unchanged.
  - _Requirements: 12.1, 12.2, 13.3, 13.5_

- [ ] 9. Documentation
  - [ ] 9.1 Add `docs/workflow-clips.md`: the publishing contract, the record, who may write and how a publisher in a container is given the group, the bound and how to change it, what LocalServer removes, and that on a device with open access anyone who reaches the device API can list and play clips.
    - _Requirements: 1.5, 6.4, 14.2_
  - [ ] 9.2 Section 22.7 of `docs/user-guide/22-device-web-ui.md`: the Clips section, the faces mark, the bound and the two routes.
    - _Requirements: 14.1_

- [ ] 10. Integration on a development machine
  - [ ] 10.1 The protocol over HTTP, under both framework generations
    - A stand-in device API with the middleware stack and the exception handlers of `src/backend/app.py`, the engine's router and the shipped media route.
    - Clips of the first producer in a clip folder: every picture size, frame rate and kind it made, with the face blur on, off and not stated.
    - The list equals the folder; a whole read has the record's SHA-256; the range forms, 416, `If-Range`, the download header; the parts joined equal the file; the requests for what is not a clip answer 404; 40 abandoned reads leave no file open; the 17th answer gets 503.
    - _Requirements: 3.1, 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.8, 4.9, 4.10, 5.4, 13.1, 13.2_
  - [ ] 10.2 A browser driven by a script, through the built UI and the routes
    - Chromium, Firefox and WebKit open the deployed workflow's page, find the Clips section, choose a clip and assert Requirement 13.4. The script also seeks back to 10 % and plays on, reads the faces marks, saves a clip through the download link, and opens the page of a workflow without clips.
    - It records the screen.
    - _Requirements: 8.1, 9.1, 9.4, 9.6, 10.2, 13.4_
  - [ ] 10.3 Cost guard
    - One, four and sixteen readers of a 30 MB clip against the stand-in: the event loop's delay, the health route's p95, a stand-in thread's rate, a client that stops reading. A guard against a regression, not a pass mark.
    - _Requirements: 4.9, 11.1_
  - [ ] 10.4 Publisher rehearsal
    - The first producer publishes into a clip root that LocalServer's own code created, as a user that is not root and has the group. The list holds every clip it wrote, and each clip read over HTTP has the bytes the producer wrote. Owner and mode are then reset as the component's start script resets them, and the producer publishes again.
    - _Requirements: 1.2, 1.4, 1.5, 3.6_

- [ ] 11. Checkpoint before anything leaves the development machine
  - A script compares the specification with what was built: the files of design 14, new, changed and not changed, against `git diff --name-status origin/main...HEAD`; the names of the design's signature blocks against the code; every acceptance criterion of Part A against a ticked task; every test file of design 12.
  - A script scans the branch's added lines and file names: no footage, clip or model file, and no device name, account id, address, bucket name or user name of a lab.
  - `python3 .github/scripts/check_windows_paths.py` passes.
  - The change is reviewed, and the review's verdict goes to the owner with the request for the go-ahead.
  - _Requirements: 12.2, 12.4, 12.5, 13.5_

- [ ] 12. USER ACTION, on the owner's go-ahead: push and build
  - Pre-build checks of `.kiro/steering/builds.md`: no build running, no Portal deploy in flight, no `cdk.out`, `GUARD_SUITE` and the preservation suite green on the head that is built. No preservation-tracked file changes, so no baseline changes.
  - Push the branch without force and without a pull request.
  - One Build Fleet build of the pushed commit for the JetPack 6 variant, submitted with the commit's 40-character SHA as its ref. It becomes the variant's newest version.
  - The build was made from the pushed commit: the job's source ref, and the SHA its log names.
  - _Requirements: 12.6_

- [ ] 13. USER ACTION: playback on a JetPack 6 device, from the built component
  - A deployment revision that changes the LocalServer version only. LocalServer comes up healthy; if it does not, or something that worked before does not, the version that ran before is restored.
  - `/aws_dda/clips` exists, owned by `dda_admin_user:dda_admin_group` with mode 770.
  - Clips of the first producer are published by a process that is not root and has the group. The number listed equals the number published; every clip read over HTTP has the SHA-256 of its record; every faces mark equals its record.
  - The files of this change in the running backend container equal the commit's.
  - The protocol script of 10.1 passes against the device, and the browser script of 10.2 plays a clip from the device.
  - What ran on the device before still works: its registrations, models and components read as before, and the backend's restart count is unchanged over 30 minutes.
  - Not checked unless sign-in is switched on for the check: the token path of the media route on a device.
  - _Requirements: 1.2, 1.5, 3.1, 4.1, 4.2, 9.1, 9.6, 10.2, 12.1, 12.6_

- [ ] 14. USER ACTION: new clips, the cost and the bound, on the same device
  - With a workflow and its producer running, every clip the producer finishes is listed with equal bytes, and its row appears on the open page without a reload.
  - Requirement 11.5: ten whole reads of a 30 MB clip in a row do not lower the workflow's run rate by more than 10 %, and the backend does not restart. The minute that holds the reads is compared with the minute before, because ten local reads take only a few seconds.
  - The bound over a 30-minute soak, with `workflowClips.retentionBytes` merged to a low value for its length and reset afterwards: the bytes in use stay within the bound after each pass, the clips removed are the oldest, the change needs no restart. The record says in which form the nucleus handed the number over.
  - _Requirements: 3.6, 7.1, 7.2, 7.3, 7.5, 8.5, 11.5_

- [ ] 15. USER ACTION: the end state, and the record
  - The device is left in the state the owner agreed to, with the way back to the earlier LocalServer version written down.
  - The results of tasks 12 to 14 are recorded here, with the build's version and without a device name, account or address.
  - _Requirements: 12.5, 12.6_

- [ ] 16. NOT STARTED, waits for the owner's decision on Q1: the clip uploader (Part B)
  - [ ] 16.1 `src/backend/workflow_engine/clips/uploader.py` (design 6): `UploadConfig`, `ClipUploadReconciler`, `ClipUploader`; off until the section is complete and valid; `boto3` imported lazily.
    - _Requirements: 15.1, 15.2, 16.1, 16.2, 16.3, 16.4, 17.1, 17.2, 17.3, 17.4, 17.6, 17.7, 19.1, 19.2, 19.3_
  - [ ] 16.2 The additions to Part A's files: the upload state as part of a published clip in `store.py`, `upload` in the list's entries, the Cloud column, the second listener in `runtime.py`.
    - _Requirements: 15.3, 17.5, 18.1, 18.2, 18.3_
  - [ ] 16.3 Tests with a stand-in S3 client, and a test that nothing starts and nothing is imported while the section is absent.
    - _Requirements: 15.1, 15.3, 16.3, 17.2, 17.5_
  - [ ] 16.4 Documentation: what the upload needs from the account, and that it puts footage of people into the cloud, with its controls.
    - _Requirements: 19.4, 19.5_
  - [ ] 16.5 USER ACTION: on a device, the upload switched on by a configuration revision for a bounded test, the objects read back, the switch turned off.
    - _Requirements: 15.2, 16.1, 16.2, 19.2_

- [ ] 17. At the pull request, not before task 13 has passed
  - The entry in `edge-cv-portal/CHANGELOG.md`, where device features are entered too. It is left out of this branch until then, because the design lists `edge-cv-portal/` as not changed.
  - Builds and device checks of the other variants, as the owner decides on Q4.
  - The repository's checks on the pull request: tracked paths, the build gate suites, CodeQL.
  - _Requirements: 12.6_

## Notes

- No preservation-tracked file changes, so no baseline is updated. The build gate still runs, and its suites are replayed before the build (task 12).
- The change adds no dependency, no database migration and no feature floor. A device with an earlier LocalServer has no Clips section and no clip routes.
- The clip folder is keyed by the workflow id, so every version of a workflow shows the same clips, and the clips stay when a version is replaced or the workflow is removed. Only the bound removes them.
- A registration that was removed keeps its page: `GET /workflows/registrations` lists only registered and invalid registrations, but `GET /workflows/registrations/{registration_id}` and the details page answer for any row. The clips of a removed workflow can still be opened by the page's address, not from the list.
- A deployed workflow with a stream camera holds its stream session while it is registered, paused or not (`src/backend/workflow_engine/stream_leases.py`). Playback does not need the stream. Whether a device is left with such a workflow registered, and its stream stopped, is part of the end state of task 15.
- The token path of the media route is covered by task 4.4 on a development machine. On a device it is checked only if sign-in is switched on for the check.
- Not verified by this plan: Safari and a browser on a phone; any variant other than JetPack 6 (Q4); CodeQL on the branch, which runs at the pull request.
