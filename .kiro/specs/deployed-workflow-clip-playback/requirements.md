# Requirements Document

## Introduction

A deployed workflow on a device can have a clip producer beside it: a process that turns the workflow's runs into annotated video clips. The first producer is the helper of the speed and prohibited-pose demo. It writes MP4 clips with a box and a speed label per person, a skeleton that turns red while a pose is prohibited, and an optional face blur. In the demo's first stage it made 250 clips on the lab's JetPack 6 device. Nothing in the product lists or plays such clips today. The device API serves the pictures of a run as JPEG files and no video, and the device web UI has no video element.

The owner's words about the output (2026-12-09):

> "mp4 good enough, playback in portal even better if shown under the results, or ont he results of the deployed workflow from the edge device is the minimum."

On 2026-12-12 the owner agreed to this recommendation: the helper keeps making the clips, and the product stores, lists and plays them. "LocalServer gets a clip folder and two routes, and the deployed workflow's page on the device gets a Clips section", with playback on the device first and playback in the Portal second.

This specification has two parts.

- **Part A, playback on the device.** LocalServer owns a clip folder per workflow, lists a workflow's clips, serves a clip with byte ranges, and keeps the folder within a bound. The deployed workflow's page of the device web UI gains a Clips section with a list and a player. This part is built in this stage.
- **Part B, the clip uploader.** LocalServer uploads published clips to the use case's results bucket, so that a later Portal change can list and play them. The owner decided on 2026-12-12 that this part is built in this stage too (Q1). It is off until it is configured, and Part A does not depend on it.

Listing and playing clips in the Portal is a later specification. Producing clips stays with the producer.

**Facts that shape the requirements** (code read at `origin/main` `f076f56d` on 2026-12-12; tests run the same day, output in the task folder `.agents/tasks/DefectDetectionApplication-speed-pose-playback-2026-12-12/early-tests/`):

- **The product plays no video.** The three run-image routes return `FileResponse(…, media_type="image/jpeg")` (`src/backend/endpoints/download_file.py:204`, `:242`, `:290`). Neither `src/frontend/src` nor `hmi/src` has a `<video>` element.
- **How the browser reaches media.** The UI calls the backend on another port of the same host (`src/frontend/src/config/Interface.tsx:46-57`), so the two are different origins. An `<img>` cannot send a header, so the image routes sit on a router without the authentication dependency and check a `token` query parameter themselves (`download_file.py:56`, `:68-74`). A `<video>` has the same limit.
- **Two generations of the web framework are in the field.** `src/backend/requirements.txt:33` pins `fastapi==0.109.2`, which brings Starlette 0.36.3. The JetPack 6 image carries FastAPI 0.162.5 and Starlette 1.7.0 on Python 3.10.12 through its vLLM layer (read from the lab's JetPack 6 device and from an image built from this repository). Tested: Starlette's `FileResponse` ignores a `Range` header under 0.36.3 (200, the whole file, no `Accept-Ranges`) and honours it under 1.7.0 (206).
- **Browsers need byte ranges.** Tested with Chromium 153, Firefox 155 and WebKit 26.6 on 14 clips of the first producer, which cover every combination of picture size, frame rate and kind it made. Through a route with byte ranges all 72 cases play, seek to 75 % and back to 10 %, and report no error. Through a route without byte ranges Chromium cannot seek at all, Firefox cannot seek past what it has downloaded, and WebKit stops with a network error after a seek.
- **The backend container** runs as root, is privileged and mounts `/aws_dda` read-write in every variant (`src/docker-compose.yaml:65-70`, `:181-189`, `:245-253`). It does not mount a user's home directory.
- **Ownership under `/aws_dda`.** At every start of the LocalServer component, `src/host_scripts/setup_dda_users.sh:160-165` sets each directory directly under `/aws_dda`, except `greengrass`, to `dda_admin_user:dda_admin_group` with mode 770, recursively. `/aws_dda` itself is `dda_system_user:dda_system_group` with mode 775 (`:155`), so only root, that user and that group can create a directory there. The device's default user is a member of `dda_admin_group`.
- **Files the build gate pins.** `src/backend/app.py`, `src/docker-compose.yaml`, the Dockerfiles, `src/backend/requirements.txt`, the recipes and `station_install/setup_station.sh` are compared with baselines (`test/backend-test/security/baselines/`, `test/backend-test/security/preservation/`, `.kiro/steering/builds.md`). Both routers this change needs are already registered (`app.py:168`, `:182`).
- **Configuration without a deployment of code.** A poller reads the LocalServer component configuration every 5 s and hands each good read to its listeners (`src/backend/workflow_engine/config_overrides.py:98`, `:367`). The tuning sample export takes its `workflowTuning` section this way and is inert without it (`src/backend/workflow_engine/tuning/sample_export.py:110`).
- **The first producer's clips.** The 250 clips of the first stage are 2.75 GB. All are H.264 High profile in yuv420p with the index at the front of the file and no audio, 1920x1080 or 1280x720, at 10 to 59.94 frames a second. A clip is 0.4 to 30.2 MB and 3.2 to 77.4 s long. By the producer's documentation it writes about 2.6 GB an hour at its densest. The analysis record it writes beside each clip is 18 KB to 7.9 MB, which is too large to read for a list.
- **Cost of serving, measured on a development machine** with the JetPack 6 image's framework versions and the device API's middleware. One whole read of a 30 MB clip at full speed took 0.24 s. While such reads ran one after another, a thread standing in for the workflow engine kept 96.5 % of its idle rate, the event loop was never late by more than 3.0 ms, and the p95 of `GET /health` was 8.1 ms against 5.5 ms idle. With 16 such reads at once the figures were 91.4 %, 24 ms and 57 ms. A client that stopped reading made the backend stop reading the file after 9 MB, and 40 clients that gave up after 1 MB left no file open. This does not replace a measurement on a device (Requirement 11.5).
- **The Portal already has a clip contract.** The dashboards specification defines the fields of a `clip_ready` event and the layout `dda-telemetry/clips/<usecase_id>/<device>/<workflow_id>/<yyyy-mm-dd>/<clipId>.mp4` with a record beside it (`.kiro/specs/workflow-telemetry-dashboards/design.md:229`, `:629`). No producer in the repository uses it.
- **The backend source runs on Python 3.10 and 3.11** (`test/backend-test/test_py310_compat.py`).

### Decisions and assumptions

These are the points this specification settles. The design gives the alternatives.

- **D-1. Clips belong to the workflow, not to one version of it.** A registration's page lists the clips of its workflow id. Each clip names the registration that made it. Reason: a new version of a workflow is a new registration, and the clips made so far should not vanish from the page on every deployment. The trigger switch follows the same rule.
- **D-2. Names and paths.** The clip folder of a workflow is `/aws_dda/clips/<workflow id>/`. A published clip is `<clip id>.mp4` with its record `<clip id>.json` beside it. The record's schema is named `dda.clip.v1`. Reason: `/aws_dda` is the data folder every variant's backend mounts, `captures/<workflow id>/` beside it holds the stills of the same workflow, and the record reuses the Portal's field names so that Part B uploads it unchanged.
- **D-3. Routes.** `GET /workflows/registrations/{registration_id}/clips` lists. `GET /workflows/registrations/{registration_id}/clips/{clip_id}/media` serves one clip and takes `token` and `download` as query parameters. Reason: they sit beside the existing registration routes, and the media route follows the existing image routes.
- **D-4. Who may write.** A clip is published by putting two files into the clip folder. Writers are processes on the device that run as root or with the group `dda_admin_group`, the group that already owns the capture and result folders. No route of the device API writes a clip. LocalServer creates the folder's root, reads it and removes from it. Reason: no new way to write over the network, no credential for a producer, and no request bodies of 30 MB through the API.
- **D-5. The bound.** All files under `/aws_dda/clips` together stay within 8 GiB by default. The value is `workflowClips.retentionBytes` in the LocalServer component configuration. The oldest clips go first, over all workflows. A fixed ceiling of 2,000 clips per workflow keeps a list affordable. There is no rule by age. Reason: the bound that protects the disk is in bytes, a configuration merge can change it without a shell on the device, and 8 GiB is about three hours of the first producer's densest output and three times the first stage's whole set.
- **D-6. The list.** A section titled Clips on the deployed workflow's page, above the Executions table, shown only while the workflow has at least one clip. A table with one row per clip, newest first, ten rows a page, with a text filter, a filter by kind and a filter by the faces mark. It refreshes every 10 s. Reason: a continuous workflow's Executions table has 50 rows that refresh every 2 s, so a section below it would sit a screen or more down, and most workflows have no producer and should see no empty section.
- **D-7. The player.** One native video element with the browser's controls, inside the section above the table. Choosing a row loads that clip and starts it. A download link saves the file. There are no thumbnails. Reason: one element means one stream from the device at a time, and the browser's own controls give seeking, full screen and playback speed without new code.
- **D-8. The faces mark.** Each listed clip shows Blurred, Not blurred or Not stated, from the clip's record. The section says that the mark is the producer's statement and that the pictures of the runs are not blurred. Reason: the owner's decision of 2026-12-12.
- **D-9. Byte ranges are written once in the product.** The media route does not rely on the framework's file response, because only one of the two framework generations handles ranges.
- **D-10. The record's hash is carried, not checked, when a clip is served.** LocalServer checks that the file's size equals the record's. Hashing 30 MB on every request would cost more than the request. Part B hashes each file once before it uploads it.
- **D-11. Part B stays off until it is configured.** A device that has not turned the upload on starts nothing for it, sends nothing and writes nothing. A setting of the upload that is not valid, or that LocalServer does not know, switches the upload off: a misspelt privacy control must not upload what the control would have kept on the device.
- **Assumptions.** A producer chooses a clip id that no other clip of the workflow has. A producer publishes files a browser can play: MP4 with H.264 video in yuv420p and the index at the front. LocalServer does not inspect or convert them. A producer states times on the device's clock.

### Questions for the owner, and the answers of 2026-12-12

The owner decides these. Each had a proposal. On 2026-12-12 the owner answered all six as proposed. The answers are choices: the go-ahead for each change outside the development machine is asked for apart, before the first of them.

- **Q1. Is the clip uploader (Part B) built into this stage's LocalServer build?** Proposal: yes, off until it is configured. Then the Portal part needs no second LocalServer build. **Decided: yes.** Part B is built in this stage, and Part A is complete without it.
- **Q2. Which clips of the first stage are published on the lab's JetPack 6 device?** It holds 250, of which 123 were made with the face blur on. Proposal: the 123 made with the blur on. **Decided: as proposed.**
- **Q3. In which state is that device left?** Proposal: it keeps the build with playback, the published clips and the first stage's folder. The demo workflow stays deployed and paused. The stream and the producer are stopped. A later build of the same variant from a branch without this change has no Clips section, so the device loses the section if it is moved to such a build. **Decided: as proposed.** The owner knew its cost: a registered workflow with a stream camera keeps its stream session whether it is paused or not, so while the stream is stopped LocalServer tries to reconnect every 30 seconds.
- **Q4. Which other LocalServer variants get a build and a device check before a pull request?** Proposal: none in this run, which opens no pull request. For another on-device change the owner asked for builds of the JetPack 5, JetPack 7 and CPU x86 images and a device check where a device is online before the pull request. Whether that applies here is the owner's call. The tests of Requirement 13.2 already run the routes under both framework generations. **Decided: as proposed.**
- **Q5. Who submits the build?** Proposal: a temporary Portal user that the build step creates and removes, as in the first stage. **Decided: as proposed.**
- **Q6. When do the build and the device change happen?** Proposal: in the first slot in which the build server for JetPack 6 and the lab device are free of the other runs, and not across the build servers' weekly reboot. The gate message names the time. **Decided: as proposed.**

### Out of scope

- Listing or playing clips in the Portal, and any Portal code or deployment.
- Producing clips: workflow nodes for tracking, speed, pose, blur or a clip writer, and clips from a live camera. The producer's code lives with its sample.
- Blurring the pictures of the runs.
- Converting, re-encoding or inspecting a clip. Thumbnails, posters, adaptive streaming and audio.
- Deleting, renaming or annotating a clip from the UI or the API. A route that uploads a clip to the device.
- A bound by age and a quota per workflow.
- The producer's own analysis record with its data per frame. It is not published, listed or served.
- The Station HMI and the MCP tool catalog.
- `clip_ready` telemetry events and the dashboards' clip gallery.
- Pull requests and merges.

## Glossary

Terms from `deployed-workflow-run-observability` keep their meaning: LocalServer, Workflow_Component, WorkflowRegistration, WorkflowExecution. From `workflow-telemetry-dashboards`: Results_Bucket, Device_Role.

- **Workflow**: what the registrations with one `workflowId` have in common. A registration is one version of it on the device.
- **Clip**: one video file about a Workflow's runs.
- **Publisher**: a process on the device that puts Clips into a Clip_Folder. It is not part of LocalServer.
- **Clip_Root**: the directory `/aws_dda/clips`.
- **Clip_Folder**: the directory `<Clip_Root>/<workflow id>/` of one Workflow.
- **Clip_Id**: the name of a Clip within its Clip_Folder. Its whole length matches `[A-Za-z0-9][A-Za-z0-9_-]{0,127}`.
- **Media_File**: the file `<Clip_Id>.mp4` in a Clip_Folder.
- **Clip_Record**: the file `<Clip_Id>.json` in a Clip_Folder, a small JSON object of the schema `dda.clip.v1` (Requirement 2).
- **Published_Clip**: a Clip whose Clip_Record is valid and whose Media_File is a regular file with one link and the size the record states.
- **Stray**: anything under the Clip_Root that is neither a Clip_Folder nor a file of a Published_Clip: a file being written, a record without its media, a media file without a valid record, any other name, a link, a subdirectory.
- **Clip_List_Route**: `GET /workflows/registrations/{registration_id}/clips`.
- **Clip_Media_Route**: `GET /workflows/registrations/{registration_id}/clips/{clip_id}/media`.
- **Clip_Bound**: the number of bytes that all files under the Clip_Root may occupy together.
- **Retention_Pass**: one run of the housekeeping that removes Strays and enforces the Clip_Bound.
- **Clips_Section**: the part of the deployed workflow's page in the device web UI that lists and plays Clips.
- **Faces_Mark**: what a Clip_Record states about the face blur: Blurred, Not blurred or Not stated.
- **Clip_Uploader**: the LocalServer service of Part B that copies Published_Clips to the Results_Bucket.
- **Upload_State**: the file `<Clip_Id>.upload.json` that the Clip_Uploader writes beside a Published_Clip, a small JSON object of the schema `dda.clip.upload.v1` with the state of the Clip's upload. It is a part of its Published_Clip.

## Requirements

### Part A: playback on the device

### Requirement 1: The clip folder and how a clip is published

**User Story:** As the author of a clip producer, I want one documented place on the device for a finished clip, so that the product lists and plays it without knowing my code.

#### Acceptance Criteria

1. THE Clip_Root SHALL be `/aws_dda/clips`. THE Clip_Folder of a Workflow SHALL be `<Clip_Root>/<workflow id>/`, with the `workflowId` of the Workflow's registrations used unchanged as one path component. A workflow id that is empty, is `.` or `..`, is longer than 255 bytes, or contains `/` or a NUL character SHALL have no Clip_Folder.
2. WHEN the workflow engine starts, LocalServer SHALL create the Clip_Root if it is absent, owned by `dda_admin_user:dda_admin_group` with mode 770. It SHALL create that one directory and never a parent of it. IF the Clip_Root cannot be created or is not a directory, THEN LocalServer SHALL start as before, the Clip_List_Route SHALL answer with an empty list, the Clip_Media_Route SHALL answer 404, and one ERROR SHALL be logged.
3. A Published_Clip SHALL consist of two regular files in its Workflow's Clip_Folder: the Media_File `<Clip_Id>.mp4` and the Clip_Record `<Clip_Id>.json`.
4. THE publishing contract SHALL be: the Publisher creates the Clip_Folder if it is absent, writes each file in that folder under a name that begins with `.`, renames the Media_File to its final name, and renames the Clip_Record to its final name last. A Clip SHALL count as published from the moment its Clip_Record has its final name. LocalServer SHALL never list or serve a file whose name begins with `.`.
5. THE writers of a Clip_Folder SHALL be processes on the device that run as root or with the group `dda_admin_group`. THE documentation SHALL say how a Publisher in a container is given that group.
6. No route of the device API SHALL create, replace or change a file under the Clip_Root. LocalServer SHALL write nothing under the Clip_Root but the Upload_State of a Published_Clip (Requirement 18.1), and SHALL otherwise only remove entries from it (Requirement 7).
7. WHEN a version of a Workflow is replaced or the Workflow is removed from the device, its Clips SHALL stay in its Clip_Folder. Only Requirement 7 removes them.

### Requirement 2: The clip record

**User Story:** As the device web UI, I want a small record beside each clip, so that I can list clips with their time, length, kind and Faces_Mark without opening a video.

#### Acceptance Criteria

1. A Clip_Record SHALL be a UTF-8 JSON object of at most 8,192 bytes with these fields:

   | Field | Required | Type and limits |
   |---|---|---|
   | `schema` | yes | the string `dda.clip.v1` |
   | `clipId` | yes | the Clip_Id, equal to the file's name without `.json` |
   | `workflowId` | yes | equal to the name of the Clip_Folder |
   | `startTs`, `endTs` | yes | whole epoch milliseconds of the first and the last frame, `0 < startTs ≤ endTs ≤ 9,999,999,999,999`, at most 3,600,000 apart |
   | `durationS` | yes | the playing time of the Media_File in seconds, a number above 0 and at most 3,600 |
   | `file.name` | yes | `<Clip_Id>.mp4` |
   | `file.bytes` | yes | the size of the Media_File, a whole number of at least 1 |
   | `file.sha256` | yes | 64 lowercase hexadecimal characters |
   | `file.width`, `file.height` | no | whole numbers, 1 to 7,680 and 1 to 4,320 |
   | `file.codec` | no | a string of at most 32 characters |
   | `file.fps` | no | a number above 0 and at most 240 |
   | `registrationId` | no | the registration that made the Clip, in the form `<workflowId>:<version>`, at most 384 characters |
   | `kind` | no | a label for the sort of clip, whose whole length matches `[a-z0-9][a-z0-9-]{0,31}` |
   | `title` | no | a string of 1 to 120 characters |
   | `faceBlur` | no | `true`, `false` or `null` |
   | `events.count` | no | how many intervals the Publisher flagged in the Clip, a whole number from 0 to 100,000 |
   | `events.labels` | no | at most 8 strings of 1 to 40 characters |
   | `attributes` | no | at most 16 objects `{label, value}`, the label 1 to 40 characters and the value at most 120 |
   | `producer.name`, `producer.version` | no | strings of at most 64 and 32 characters |

2. A string of a Clip_Record SHALL contain no control character and no unpaired surrogate, so that the Clip_List_Route can write it as UTF-8. A field the table does not name SHALL be ignored and SHALL NOT be returned by the Clip_List_Route.
3. IF a Clip_Record is not a regular file with exactly one link, is larger than 8,192 bytes, is not a JSON object, or breaks a rule of criteria 1 and 2, THEN its Clip SHALL NOT be listed or served, the Clip_List_Route SHALL count it in `skipped`, and LocalServer SHALL log one WARNING for that version of the file, naming the file and the rule.
4. A Clip SHALL be listed and served only while its Media_File is a regular file with exactly one link and a size equal to `file.bytes`.
5. THE fields `clipId`, `startTs`, `endTs`, `durationS`, `file.name`, `file.bytes`, `file.sha256`, `file.width`, `file.height` and `file.codec` SHALL carry the meaning and stay within the limits of the same fields of `clip_ready.data` in the `workflow-telemetry-dashboards` design, section 4.2. Every Clip_Id SHALL be a valid `clipId` there.
6. LocalServer SHALL NOT compare the Media_File's content with `file.sha256` when it lists or serves a Clip.

### Requirement 3: Listing a workflow's clips

**User Story:** As the device web UI, I want the clips of a deployed workflow as one list, newest first, so that I can show them on the workflow's page.

#### Acceptance Criteria

1. THE Clip_List_Route SHALL answer 200 with `{workflowId, total, clips, skipped, storage}`. `clips` SHALL hold the Published_Clips of the registration's Workflow, whichever registration made them, ordered by `startTs` descending and then by `clipId` descending. `total` SHALL be the number of Published_Clips in the Clip_Folder.
2. Each entry of `clips` SHALL carry the validated fields of its Clip_Record in the record's shape, without `schema` and `workflowId`, and `publishedAt`, the modification time of the Clip_Record in epoch milliseconds.
3. THE Clip_List_Route SHALL take `limit`, a whole number with the default 2,000, and SHALL bring a value outside 1 to 2,000 to the nearer end of that range. It SHALL return the newest `limit` Clips.
4. `storage` SHALL be `{limitBytes, usedBytes}`: the Clip_Bound in force, and the bytes under the Clip_Root as the last Retention_Pass counted them. `usedBytes` SHALL be `null` before the first pass. IF the bound and the bytes in use cannot be read, THEN `storage` SHALL be `null` and the rest of the answer SHALL be as criteria 1 to 3 say.
5. IF the registration is unknown, THEN the Clip_List_Route SHALL answer 404. IF the Workflow has no Clip_Folder, or reading the Clip_Folder fails, THEN it SHALL answer 200 with an empty `clips`, `total` 0 and `skipped` 0. Nothing a Publisher puts into a Clip_Folder SHALL make it answer 500.
6. WHEN a Clip_Record gets its final name before a request starts, THE answer to that request SHALL contain the Clip.
7. A request SHALL read the Clip_Folder's directory once and SHALL NOT read again a Clip_Record whose file has not changed since an earlier request.
8. THE Clip_List_Route SHALL be a route of the workflow engine's router and SHALL carry that router's authentication dependency (Requirement 6).

### Requirement 4: Serving a clip

**User Story:** As a user of the device web UI, I want to play a clip and jump to any point of it, so that I can look at what the workflow saw.

#### Acceptance Criteria

1. WHEN a request names a Published_Clip and has no `Range` header, THE Clip_Media_Route SHALL answer 200 with the Media_File's bytes, `Content-Type: video/mp4`, a `Content-Length` equal to the file's size, `Accept-Ranges: bytes`, a strong `ETag`, `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff` and `Content-Disposition: inline`.
2. WHEN the `Range` header names one range as `bytes=<first>-<last>`, `bytes=<first>-` or `bytes=-<length>`, THE Clip_Media_Route SHALL answer 206 with exactly those bytes, `Content-Range: bytes <first>-<last>/<size>` and the matching `Content-Length`. A `<last>` past the end of the file SHALL mean the file's last byte.
3. IF `<first>` is at or past the end of the file, or `<length>` is 0, THEN THE Clip_Media_Route SHALL answer 416 with `Content-Range: bytes */<size>`.
4. IF the `Range` header names several ranges, uses another unit, is malformed, or has a `<last>` below its `<first>`, THEN THE Clip_Media_Route SHALL ignore it and answer as in criterion 1.
5. WHEN a request has `If-Range`, THE Clip_Media_Route SHALL honour its `Range` header only if the `If-Range` value equals the Clip's current `ETag`, and SHALL otherwise answer as in criterion 1.
6. WHEN the query has `download=true`, THE `Content-Disposition` SHALL be `attachment; filename="<Clip_Id>.mp4"`.
7. IF the registration is unknown, the `clip_id` does not match the Clip_Id pattern, or the Workflow's Clip_Folder holds no Published_Clip of that id, THEN THE Clip_Media_Route SHALL answer 404 with one message for all three cases.
8. THE Clip_Media_Route SHALL behave as criteria 1 to 7 say under FastAPI 0.109.2 with Starlette 0.36 and under FastAPI 0.162 with Starlette 1.7, and SHALL NOT use the framework's file response to handle ranges.
9. WHEN the client closes the connection, THE Clip_Media_Route SHALL stop reading the file and close it. After 40 reads of a 30 MB Clip that the client abandons after 1 MB, the backend process SHALL hold no more open files than before them.
10. WHILE 16 answers of the Clip_Media_Route are being sent, THE route SHALL answer a further request with 503 and `Retry-After: 2`.
11. THE Clip_Media_Route SHALL answer the `GET` method only.
12. THE Clip_Media_Route SHALL hold no database connection while an answer is being sent. WHILE 16 answers are being sent, every other route of the device API SHALL answer as it does without them.

### Requirement 5: Containment

**User Story:** As the owner of a device, I want the clip routes to serve clips and nothing else, so that a process that may write clips cannot make the backend, which runs as root, hand out other files.

#### Acceptance Criteria

1. THE path of a file the routes open SHALL be built from the Clip_Root, the `workflowId` of the registration's database row and a `clip_id` that matches the Clip_Id pattern. No other value of a request SHALL become part of a path.
2. THE routes and the Retention_Pass SHALL NOT follow a symbolic link at the Clip_Root, at a Clip_Folder or at a file. An entry that is a symbolic link SHALL be treated as absent by the routes and as a Stray by the Retention_Pass.
3. THE routes SHALL serve a file only if it is a regular file with exactly one link, and SHALL make these checks on the open file they then read from.
4. WHEN a request's `clip_id` is the id of another Workflow's Clip, contains `..`, an encoded `/`, a NUL character or an absolute path, THE Clip_Media_Route SHALL answer 404 and SHALL open no file outside the registration's Clip_Folder.
5. LocalServer SHALL read at most 8,193 bytes of a Clip_Record. No value of a Clip_Record SHALL become part of a path, of a response header or of markup. The device web UI SHALL render a Clip_Record's strings as text.
6. THE Clip_Media_Route SHALL send `Content-Type: video/mp4` with `X-Content-Type-Options: nosniff` whatever the file contains.

### Requirement 6: Authentication and exposure

**User Story:** As the owner of a device, I want clips behind the same sign-in as the rest of the device API, so that playback opens no new door.

#### Acceptance Criteria

1. THE Clip_List_Route SHALL require what every route of the workflow engine's router requires (`authorize_request`).
2. THE Clip_Media_Route SHALL take the credential from the `token` query parameter and apply the decision the existing run-image routes apply (`authorize_credential`): open access while neither sign-in mechanism is on, and otherwise a valid session token or bearer. IF the credential is missing or invalid while a mechanism is on, THEN it SHALL answer 401 before it reads the database or opens a file.
3. This feature SHALL add no credential, role, permission or configuration of the sign-in, and SHALL write no token to a log.
4. THE documentation SHALL state that on a device with open access anyone who can reach the device API can list and play clips, as they can view the pictures of the runs today.

### Requirement 7: The bound on the clip folder

**User Story:** As the owner of a device, I want the clip folder to stay within a size I can set, so that a producer cannot fill the disk.

#### Acceptance Criteria

1. AFTER each Retention_Pass, the files under the Clip_Root SHALL together occupy at most the Clip_Bound, not counting Strays younger than 900 s.
2. THE Clip_Bound SHALL be the value of `workflowClips.retentionBytes` in the LocalServer component configuration, a whole number from 67,108,864 to 1,099,511,627,776. IF the value is absent, is not a whole number or is outside that range, THEN the Clip_Bound SHALL be 8,589,934,592 (8 GiB), and for a value that is present LocalServer SHALL log one WARNING naming it. No value SHALL switch the bound off.
3. WHEN the configuration value changes, THE next Retention_Pass SHALL apply it, without a restart of LocalServer, and LocalServer SHALL log one INFO line with the new Clip_Bound.
4. THE first Retention_Pass after the workflow engine starts SHALL run once the component configuration has been read, or 60 s after the start if it has not been read by then. A Retention_Pass SHALL run every 60 s after the first.
5. WHEN the files under the Clip_Root occupy more than the Clip_Bound, THE Retention_Pass SHALL remove Published_Clips, the one with the lowest `startTs` first and the lower `clipId` first among equals, over all Workflows, until the bound holds or no Published_Clip remains.
6. WHEN a Clip_Folder holds more than 2,000 Published_Clips, THE Retention_Pass SHALL remove its oldest ones in the order of criterion 5 until 2,000 remain.
7. THE Retention_Pass SHALL remove every Stray, and every empty Clip_Folder, whose content and whose directory entry have both been unchanged for more than 900 s. A file that was moved into a Clip_Folder less than 900 s ago SHALL count as changed, whatever its modification time.
8. WHEN a Clip is removed while an answer of the Clip_Media_Route is being sent for it, that answer SHALL complete with the Clip's bytes, and later requests for the Clip SHALL get 404.
9. IF a step of a Retention_Pass fails, THEN the failure SHALL be logged, the rest of the pass and the next pass SHALL run, and LocalServer and the workflow engine SHALL keep running. A pass that removed something SHALL log one INFO line with the number of Clips and Strays removed and their bytes.
10. THE Clips of a Workflow that is no longer on the device SHALL be subject to the same rules.

### Requirement 8: The Clips section: the list

**User Story:** As a user of the device web UI, I want the clips of a deployed workflow on its page, so that I find them where I look at the workflow's results.

#### Acceptance Criteria

1. WHILE the newest answer of the Clip_List_Route for a registration holds at least one Clip, or a Clip is open in the player, THE deployed workflow's page SHALL show the Clips_Section between the continuous status panel and the Executions table. Otherwise, and before the first answer, the page SHALL show no Clips_Section and no placeholder for it. IF a refresh fails, THEN the Clips_Section SHALL keep the last answer.
2. THE Clips_Section SHALL list the Clips in a table with the columns **Started** (`startTs` in the browser's time zone, to the second), **Clip** (the `title`, else the Clip_Id), **Kind** (the `kind`, by its name where criterion 8 gives one), **Length** (`durationS` as minutes and seconds), **Flagged** (`events.count` and the `events.labels`), **Faces** (the Faces_Mark), **Version** (the version part of `registrationId`), **Size** and **Actions**. A value the Clip_Record does not have SHALL show as `-`.
3. THE table SHALL show the newest Clip first, 10 Clips a page with a pagination control, and SHALL allow sorting by **Started**, **Length** and **Size**.
4. THE Clips_Section SHALL have a text filter over the title, the Clip_Id, the kind as the Clip_Record has it and as the table shows it, and the labels, a choice of one kind among those present, each as the table shows it, and a choice of one Faces_Mark. Its heading SHALL show how many Clips match.
5. THE Clips_Section SHALL ask the Clip_List_Route again every 10 s while the page is open and in the foreground. A refresh SHALL NOT change the filter, the sorting, the page or the Clip that is playing.
6. THE Clips_Section SHALL state the Clip_Bound and the bytes in use from `storage`, and that the oldest Clips are removed first. WHEN `total` is larger than the number of Clips returned, it SHALL state both numbers.
7. WHEN no Clip matches the filter, THE table SHALL say so in its empty state. WHEN the list is empty while a Clip is open in the player, THE table SHALL say that the Workflow has no Clip on the device now.
8. THE Clips_Section SHALL show a `kind` it knows by a name in words, in the table, in the choice of one kind and in the player: `source-rate` as **Every frame**, `analyzed` as **Analyzed frames**, `source-rate-event` as **Flagged moment, every frame** and `analyzed-event` as **Flagged moment, analyzed frames**. A `kind` it does not know SHALL show as the Clip_Record has it, and a Clip of such a kind SHALL be listed, filtered and played like any other. The names SHALL be the Clips_Section's alone: the Clip_Record, the Clip_List_Route and the Clip_Uploader keep the `kind`.
9. WHILE the table is wider than its place in the page, THE table SHALL scroll sideways inside the Clips_Section and SHALL NOT make the page wider than the window, and the **Actions** column SHALL stay in view, so that the link of criterion 9.4 can be used in every row without scrolling sideways. IF that place is narrower than the **Actions** column and 148 px together, THEN the **Actions** column MAY scroll with the table.

### Requirement 9: The Clips section: the player

**User Story:** As a user of the device web UI, I want to play a clip in the page, seek in it and save it, so that I do not need a shell on the device.

#### Acceptance Criteria

1. WHEN the user chooses a Clip in the table, THE Clips_Section SHALL show a player above the table with one `video` element that has the browser's controls, loads the Clip from the Clip_Media_Route and starts playing, and the page SHALL move so that the `video` element is in view. WHILE sign-in is on, the element's address SHALL carry the session's token as the `token` query parameter: the token of the token sign-in while that is on, and otherwise the token of the local login's stored session. The links of criterion 4 SHALL carry the same token.
2. THE page SHALL have at most one `video` element at a time. WHEN the user chooses another Clip, the player SHALL load that one. WHEN the user closes the player, the element SHALL be removed.
3. THE player SHALL show the Clip's start time, length, kind as criterion 8.8 shows it, Faces_Mark, version, picture size, file size, flagged labels, attributes and producer.
4. THE player and each table row SHALL offer a link that saves the Clip through the Clip_Media_Route with `download=true`.
5. IF the `video` element reports an error, THEN the player SHALL show a message in place of the `video` element and keep the link of criterion 4. IF the Clip is no longer in the list, THEN the message SHALL say that the Clip was removed to keep the clip folder within its bound. WHEN the user chooses the Clip again, the player SHALL load it again.
6. WHEN the user moves the position in a Clip through the browser's controls, playback SHALL continue from that position.

### Requirement 10: The faces mark

**User Story:** As a person responsible for privacy, I want each listed clip marked as made with the face blur on or off, so that I know which clips show faces.

#### Acceptance Criteria

1. THE Faces_Mark of a Clip SHALL be **Blurred** when its Clip_Record has `faceBlur: true`, **Not blurred** when it has `faceBlur: false`, and **Not stated** when the field is absent or `null`.
2. THE Clips_Section SHALL show the Faces_Mark of every Clip in the table and in the player.
3. THE Clips_Section SHALL say that the Faces_Mark is what the Clip's producer recorded and that the pictures of the Workflow's runs are not blurred.
4. LocalServer SHALL pass `faceBlur` through unchanged and SHALL NOT examine a Clip's picture.

### Requirement 11: Cost and isolation

**User Story:** As an operator, I want playback to leave the workflows alone, so that looking at a clip never costs a run.

#### Acceptance Criteria

1. THE Clip_Media_Route SHALL read a Media_File in pieces of at most 262,144 bytes on worker threads, never on the event loop, and SHALL hold at most one piece per answer in its own memory.
2. No code of this feature SHALL run as part of a workflow run. The workflow executor SHALL NOT change.
3. IF any part of this feature fails to start or fails later, THEN LocalServer, the workflow engine and every other route SHALL work as before.
4. ON a device without a Clip, a Retention_Pass SHALL do no more than read the empty Clip_Root.
5. ON a device that runs a continuous workflow, ten whole reads of a 30 MB Clip in a row SHALL NOT lower the workflow's run rate by more than 10 % against the minute before them, and the backend SHALL NOT restart. This criterion is checked on a device from a built and deployed component and is reported as pending until then.

### Requirement 12: Preservation, compatibility and the build

**User Story:** As a maintainer, I want the change to add and not to alter, so that devices, builds and tests behave as before.

#### Acceptance Criteria

1. No existing route, response shape, page or database table SHALL change. The existing test files of the deployed workflow's page SHALL pass unchanged.
2. THE change SHALL NOT touch `src/backend/app.py`, `src/docker-compose.yaml`, a Dockerfile, `src/backend/requirements.txt`, a recipe or `station_install/setup_station.sh`, SHALL add no dependency to the backend or the frontend, and SHALL add no database migration.
3. THE backend code SHALL parse and run on Python 3.10 and 3.11.
4. A device with an earlier LocalServer SHALL have no Clips_Section and no clip routes. THE change SHALL add no feature floor and SHALL NOT change how a workflow is packaged.
5. THE branch SHALL hold no footage, clip or model file, and no device name, account id, address, bucket name or user name of a lab.
6. THE change SHALL count as verified for an architecture only after a component built from it ran on a device of that architecture (`.kiro/steering/builds.md`). It SHALL NOT be proposed for `main` before that. Each commit message SHALL say what was verified and where.

### Requirement 13: Tests

**User Story:** As a reviewer, I want each requirement shown by a test, so that I do not rely on an impression.

#### Acceptance Criteria

1. THE backend tests SHALL cover what the Clip_List_Route returns, a whole read of a Clip whose bytes have the SHA-256 of its record, reads of parts of a Clip that joined equal the file, and requests for files outside a Workflow's Clips (Requirements 3, 4 and 5).
2. THE tests of the Clip_Media_Route SHALL pass under FastAPI 0.109.2 and under the FastAPI version of the JetPack 6 image.
3. THE frontend tests SHALL cover when the Clips_Section shows, each column, the three Faces_Marks, the filters, the address of the `video` element with and without a token, the download link and the error message.
4. A browser driven by a script SHALL play a Clip through the Clip_Media_Route and the Clips_Section and SHALL seek in it: the `video` element reaches `readyState` 3, its `duration` is within 0.1 s of the record's, its picture has the record's width and height, a seek to 75 % of the length lands within 0.25 s of the target, and its `error` is `null`. The script lives in the task folder.
5. THE existing backend suite under `test/backend-test/workflow_engine`, the build's guard suites, and the device web UI's tests and production build SHALL pass.
6. THE backend tests SHALL cover the Clip_Uploader with a stand-in for the storage service: the configuration, the selection, the keys, the three tries of an object and the later rounds, every state of an Upload_State, and that nothing is started, sent or written and the storage client is not imported while the upload is not configured (Requirements 15 to 19).

### Requirement 14: Documentation

**User Story:** As a user and as the author of a producer, I want the feature described where I look for it.

#### Acceptance Criteria

1. Section 22.7 of the user guide (`docs/user-guide/22-device-web-ui.md`) SHALL describe the Clips_Section, the Faces_Mark, the Clip_Bound and the two routes.
2. A new page `docs/workflow-clips.md` SHALL give the publishing contract of Requirement 1, the Clip_Record of Requirement 2, who may write, the Clip_Bound and how to change it, what LocalServer removes, and the statement of Requirement 6.4.

### Part B: the clip uploader

Part B reads the folder and the record of Part A. The owner decided on 2026-12-12 that it is built in this stage (Q1).

### Requirement 15: Off until configured

**User Story:** As the owner, I want the upload to be a switch in the configuration, so that a device sends no footage anywhere until I turn it on.

#### Acceptance Criteria

1. THE Clip_Uploader SHALL run only while `workflowClips.upload` in the LocalServer component configuration has `enabled` true, a `bucket` and a `prefix` that ends in `/`, every other setting of the section is valid, the section holds no key this specification does not name, and the device's thing name is known. In every other case it SHALL start no thread, create no S3 client, send no request and write no Upload_State. FOR a section that asks for an upload and cannot have one, LocalServer SHALL log one WARNING per distinct problem, naming the key.
2. WHEN the section changes, THE Clip_Uploader SHALL follow within 10 s, without a restart of LocalServer. WHEN it is switched off, it SHALL start no further object, and an upload in flight SHALL end at its next part.
3. Part A SHALL behave the same whether the Clip_Uploader is absent, off, on or failing.

### Requirement 16: What is uploaded, and where to

**User Story:** As the Portal, I want each clip and its record at a known key, so that I can list and play the clips of a device.

#### Acceptance Criteria

1. FOR each Published_Clip it selects, THE Clip_Uploader SHALL put the Media_File at `<prefix><thing name>/<workflow id>/<yyyy-mm-dd>/<Clip_Id>.mp4` and then its record at the same key ending in `.json`, with the UTC date of `startTs`. With `prefix` set to `dda-telemetry/clips/<usecase id>/` this is the layout of the `workflow-telemetry-dashboards` design, section 12.1.
2. THE Media_File SHALL be uploaded with the content type `video/mp4` and its SHA-256 as object metadata. THE uploaded record SHALL be the validated Clip_Record with `deviceId` and `uploadedAt` added.
3. BEFORE it uploads a Media_File, THE Clip_Uploader SHALL compute its SHA-256. IF it differs from `file.sha256`, THEN the Clip SHALL NOT be uploaded and its Upload_State SHALL say `failed` with the reason `sha256_mismatch`.
4. THE Clip_Uploader SHALL select the Published_Clips whose Upload_State does not say `uploaded` or `failed`, whose `startTs` is at most `maxAgeHours` old (1 to 720, default 24), whose `kind` is in `kinds` when that list is given, and whose `faceBlur` is `true` when `requireFaceBlur` is `true` (default `false`). It SHALL take the newest first and upload one object at a time. FOR a Clip it does not select it SHALL send nothing and write no Upload_State, so that a later configuration can still select the Clip.

### Requirement 17: Reliability and limits

**User Story:** As an operator, I want uploads to be bounded and to retry, so that a weak uplink neither loses clips silently nor harms the device.

#### Acceptance Criteria

1. THE Clip_Uploader SHALL upload a Media_File in parts and SHALL hold at most 16 MiB of it in memory.
2. THE Clip_Uploader SHALL try an object 3 times with waits of 5 s, 30 s and 120 s. A Clip that still fails SHALL be tried again every 15 minutes while criterion 16.4 selects it, and SHALL then stay `failed`. BETWEEN those rounds its Upload_State SHALL say `pending` with the reason of the last failure.
3. A Media_File larger than `maxClipBytes` (default 268,435,456) SHALL NOT be uploaded and its Upload_State SHALL say `skipped` with the reason `too_large`. WHEN a later `maxClipBytes` allows its size, the Clip SHALL be selected again.
4. WHEN `maxBytesPerSecond` is given (at least 65,536), THE Clip_Uploader SHALL stay within it from one Clip to the next: it SHALL begin the next Clip only when the bytes it handed to S3 for the Clip before, the Media_File and the record each counted once for every try of criterion 2, divided by the time since that Media_File first began to be sent, are within the limit. THE limit bounds this average and does not smooth the traffic: the bytes of a Clip leave in pieces of about 1 MiB, each at the speed of the line, so a Clip of less than 1.25 MiB leaves at once.
5. THE Clip_Uploader SHALL never delay the Clip_List_Route, the Clip_Media_Route or a Retention_Pass. A Clip that a Retention_Pass removes before its upload SHALL simply not be uploaded.
6. WHEN `bucketOwner` is given, every S3 request SHALL carry it as the expected bucket owner. A bucket named `dda-inference-results-<account id>` SHALL be expected to belong to the account in its name, as for the product's other uploads, and a `bucketOwner` that names another account SHALL make the section not valid.
7. WHILE it is on, THE Clip_Uploader SHALL log one INFO line every 10 minutes with the Clips uploaded, failed, skipped and pending and the bytes sent.

### Requirement 18: State and visibility

**User Story:** As a user of the device web UI, I want to see whether a clip reached the cloud.

#### Acceptance Criteria

1. THE Clip_Uploader SHALL record the outcome for a Clip in its Upload_State. An Upload_State SHALL count as part of its Published_Clip for Requirement 7 and SHALL be removed with it.
2. WHILE the Clip_Uploader is configured, each entry of the Clip_List_Route SHALL carry `upload` with `state` (`pending`, `uploaded`, `failed` or `skipped`), a `reason` when there is one, and `uploadedAt`. It SHALL NOT carry the bucket or the key. A Clip without an Upload_State SHALL show `pending` when criterion 16.4 selects it, and `skipped` with the reason (`kind`, `face_blur`, `too_old` or `too_large`) when it does not.
3. WHILE entries carry `upload`, THE Clips_Section SHALL show a **Cloud** column with the state.

### Requirement 19: Security and privacy of uploads

**User Story:** As the owner, I want uploads to use what the device already has and to go only where I pointed them.

#### Acceptance Criteria

1. THE Clip_Uploader SHALL use the credentials the backend container already receives from the device's token exchange. It SHALL store no credential and log none.
2. THE Clip_Uploader SHALL write only to the configured bucket and under `<prefix><thing name>/`. Every key SHALL be built from the configured prefix, the thing name, the workflow id of the Clip_Folder and the validated Clip_Id.
3. An error text that is stored in an Upload_State or shown SHALL be at most 200 characters and SHALL pass the product's redaction of credentials and signed addresses. THE reason of a failed upload SHALL be the storage service's error code with the operation, or else the class of the error, and never the error's message, which can name the bucket and the key. THE message SHALL go to the LocalServer log, through the same redaction.
4. THE documentation SHALL name what the upload needs from the account: that the Device_Role may put objects under the prefix in the bucket, and that the bucket expires them. This specification SHALL change no IAM policy and no bucket.
5. THE documentation SHALL state that an upload puts footage of people into the cloud, and SHALL name the controls: the switch, `kinds`, `requireFaceBlur` and the bucket's expiry rule.
