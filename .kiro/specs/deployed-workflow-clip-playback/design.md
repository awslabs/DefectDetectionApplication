# Design Document: Clip playback for deployed workflows on the device

*Design revision 8 (2026-12-19): Parts A and B as they were built, a follow-up of two points in the Clips section before the pull request, what the pull request adds, and what changed after it was opened. Section 18 lists what changed in Part A against revision 1 while building, section 19 what changed in Part B against the design of revision 2, section 20 what changed after the review of revision 3, section 21 what the follow-up changed, section 22 what changed at the pull request, section 23 what changed after the pull request was opened, and section 24 what changed after `main` changed the checks' job a second time, each with its reason. Code read at `origin/main` `f076f56d`. The evidence of section 16 is in the task folder `.agents/tasks/DefectDetectionApplication-speed-pose-playback-2026-12-12/`, under `early-tests/` and `proofs/`, and that of the follow-up in the task folder `.agents/tasks/DefectDetectionApplication-speed-pose-playback-followup-2026-12-14/`, under `proofs/`.*

## Overview

A clip producer beside a deployed workflow puts each finished clip, an MP4 file and a small JSON record, into a folder that LocalServer owns: `/aws_dda/clips/<workflow id>/`. LocalServer does three things with that folder. A new route of the workflow engine lists a workflow's clips from the records. A new route beside the run-image routes serves one clip with HTTP byte ranges, which a browser needs to seek. A housekeeping thread keeps the whole folder within a byte bound and removes what is not a clip. The deployed workflow's page of the device web UI gains a Clips section that polls the list, shows it in a table and plays the chosen clip in one native `video` element. The change adds four small backend modules, two route functions, one start-up block, one UI panel with a helper module, and two API client functions. It changes no existing route, page, table, recipe, compose file or dependency, and no code of it runs inside a workflow run.

The clip uploader (Part B of the requirements) is the fourth module (section 6). It reads the same folder and is inert until configured. The owner decided on 2026-12-12 that it is built in this stage. Nothing of sections 3 to 5 needs it: the store, the media response, the housekeeping and the routes do not import it.

**Technology stack (locked once approved).**

- **Backend:** Python, source-compatible with 3.10 and 3.11, in the LocalServer backend container. FastAPI and Starlette as each image carries them: FastAPI 0.109.2 with Starlette 0.36.3 by `src/backend/requirements.txt`, and FastAPI 0.162.5 with Starlette 1.7.0 in the JetPack 6 image. uvicorn 0.23.2. `anyio`, which Starlette already depends on. The standard library otherwise (`os`, `stat`, `json`, `re`, `threading`, `weakref`). No new package.
- **Frontend:** React 18, TypeScript 4.9, `@cloudscape-design/components`, `@cloudscape-design/collection-hooks`, `@tanstack/react-query` 4 and axios, all in `src/frontend/package.json` today, and the HTML `video` element. No new package.
- **Part B:** `boto3`, which the image has, with its managed transfer run without threads, and the credentials the container already gets from the device's token exchange.
- **Tests:** pytest, hypothesis and the FastAPI test client for the backend; jest through `react-scripts test` with Testing Library for the frontend; Playwright 1.63 in the task folder for the scripted browser check.
- **Not used:** no database table or migration, no recipe, compose file, Dockerfile or `requirements.txt` change, no change to `src/backend/app.py`.

### Requirements coverage map

| Requirement | Design section |
|---|---|
| R1 The clip folder and publishing | §1.1, §1.2, §3 |
| R2 The clip record | §1.3, §3.3, §4.1 |
| R3 Listing | §4.1, §4.4 |
| R4 Serving a clip | §1.5, §4.2, §4.4 |
| R5 Containment | §4.1, §4.2, §9 |
| R6 Authentication and exposure | §1.4, §4.4 |
| R7 The bound | §1.6, §4.3 |
| R8, R9, R10 The Clips section | §1.7, §5 |
| R11 Cost and isolation | §4.2, §4.5, §12 |
| R12 Preservation and the build | §13, §14 |
| R13 Tests | §12 |
| R14 Documentation | §14 |
| R15 to R19 The clip uploader | §1.8, §6 |

## 1. Decisions

### 1.1 Where clips live: a folder per workflow under `/aws_dda/clips` (R1, D-1, D-2)

Three places were possible.

- *In the run folders,* `/aws_dda/captures/<workflow id>/<execution id>/`. A clip spans many runs, the continuous runs' folders are evicted by the run retention within minutes, and a producer would have to write as root into folders the engine owns.
- *The producer's own output folder, named in a setting.* The backend container mounts `/aws_dda` and no home directory (`src/docker-compose.yaml:70`, `:189`, `:253`), and a path from a setting is a containment risk for a process that runs as root.
- *A folder of its own under `/aws_dda`.* Mounted in every variant, bounded on its own, and with the ownership every other user directory there has.

**Chosen: `/aws_dda/clips/<workflow id>/`.** The folder is keyed by the workflow id, not by the registration id, so the clips survive a new version of the workflow. `captures/<workflow id>/` beside it holds the stills of the same workflow, and the cloud layout of the dashboards specification has the same `clips/` segment. The name was free on the lab's JetPack 6 device.

### 1.2 How a clip gets there, and who may write (R1.4 to R1.6, D-4)

- *A file drop by local processes of the group `dda_admin_group`.* No new network write path. The producer needs no credential when sign-in is on. Publishing is two renames.
- *An upload route.* The producer would need no access to the file system. It adds request bodies of 30 MB to the API, a machine credential for the producer, size limits and a second place where footage enters the device.
- *LocalServer copies from the producer's folder.* See 1.1.

**Chosen: the file drop.** `src/host_scripts/setup_dda_users.sh:160-165` sets every directory directly under `/aws_dda` to `dda_admin_user:dda_admin_group` with mode 770 at each component start, recursively, so the group is the access rule for the Clip_Root whether this design wants it or not. The device's default user is in that group. A producer in a container is started with the group's id as a supplementary group. LocalServer, which is root, creates the Clip_Root, because `/aws_dda` itself is writable only by root, `dda_system_user` and `dda_system_group`.

What a writer can do is therefore part of the threat model: a process with that group can put any file, link or directory into the folder. Sections 4.1 and 4.2 treat everything in the folder as untrusted input to a process that runs as root.

### 1.3 The record: a small product schema, `dda.clip.v1` (R2, D-2)

The first producer's own record per clip is 18 KB to 7.9 MB, with data for every frame. A list cannot read that. The product therefore defines a record of at most 8,192 bytes that any producer can write: identity, times, the file's facts, and a few display fields.

- **Names are the Portal's.** `clipId`, `startTs`, `endTs`, `durationS` and `file.{name, bytes, sha256, width, height, codec}` are the fields of `clip_ready.data` in the dashboards design (section 4.2 there), with its limits. The Clip_Id pattern is a subset of the Portal's (`[A-Za-z0-9._:-]`, 128 at most): it drops `.` and `:`, so a clip id is always one file-name stem and one URL path segment.
- **Display fields are generic.** `kind` is a short machine label, `title` a human one, `events` a count with up to eight labels for what the producer flagged, `attributes` up to sixteen label and value pairs. The first producer puts its speed unit and its scale note into `attributes`. LocalServer's backend does not interpret any of them. The device web UI shows a name in words for four kinds, and any other kind as the record has it (5.2). The record keeps the label.
- **`faceBlur` is a field of its own** because the owner asked for the mark on every listed clip, and because Part B can filter on it.
- **The producer's analysis record is not part of the contract.** It stays in the producer's folder.

### 1.4 Two routes, the second with the token in the query (R3, R4, R6, D-3)

- **List:** `GET /workflows/registrations/{registration_id}/clips` on the workflow engine's router (`src/backend/workflow_engine/api.py`), which carries `authorize_request` (`src/backend/endpoints/route/access_log_router.py:118`).
- **Media:** `GET /workflows/registrations/{registration_id}/clips/{clip_id}/media` on `unauthenticated_router` of `src/backend/endpoints/download_file.py`, with `validate_token_in_query_param(token)` as its first statement, exactly as the three run-image routes (`:177-299`).

A `video` element cannot send an `Authorization` header, as an `img` cannot. The alternative, fetching the clip with a header and playing a blob, needs no token in the address, but it loads the whole clip before the first frame and keeps it in the page's memory. The existing image routes set the pattern, and the token is not logged: the media route's router has no access-log route class, and uvicorn's access log is off (`src/backend/app.py:395`, `:401`). The device web UI sets no content security policy (`src/frontend/nginx.conf`), so a `video` element may load from the API's origin as the `img` elements do.

Both routers are registered in `app.py` already (`:168`, `:182`), so that pinned file does not change. The paths collide with no existing route: no existing route has five segments after `/workflows`, and the list route's first segment is the literal `registrations`, which the engine's router matches before the legacy `/workflows/{workflowId}` routes.

The media route takes a registration id and not a workflow id, so that every address the UI builds comes from a registration it already shows, and so that the workflow id that becomes a path component is read from the database and never from the request.

### 1.5 Byte ranges are implemented in the product (R4.8, D-9)

Starlette's `FileResponse` handles `Range` only in its newer versions. `requirements.txt` pins FastAPI 0.109.2, which brings Starlette 0.36.3, and the JetPack 6 image has Starlette 1.7.0. Tested: under 0.36.3 `FileResponse` answers a range request with 200 and the whole file, under 1.7.0 with 206. A route built on it would seek on JetPack 6 and not on JetPack 5 or x86. Tested as well: without byte ranges Chromium cannot seek, Firefox cannot seek past what it has downloaded, and WebKit fails after a seek.

- *Raise the FastAPI pin.* It changes `requirements.txt`, a pinned file, and every image's dependency set, for one route.
- *Write the range handling once.* About 120 lines on `StreamingResponse`, which both generations have, with the same behaviour everywhere.

**Chosen: write it once** (`workflow_engine/clips/media.py`). `StreamingResponse` is used and not a hand-written ASGI response because it already stops the body when the client disconnects in both generations, also behind the function middleware `app.py` installs. A prototype of this module passed 63 protocol checks under both generations with the device API's middleware (section 16).

### 1.6 The bound: bytes for the whole folder, 8 GiB by default, in the component configuration (R7, D-5)

**What is bounded.** Bytes, count and age were possible.

- Bytes protect the disk, which is the failure that takes LocalServer down.
- A count alone does not: clips are 0.4 to 30 MB.
- An age rule is a privacy rule. It is a product decision of its own, a 30-minute soak cannot show it, and the cloud copy has its own expiry. It is out of scope.

**Chosen: bytes over everything under the Clip_Root,** oldest clip first by `startTs` over all workflows, as the persisted continuous runs are capped per device and not per workflow (`src/backend/workflow_engine/run_retention.py`). Everything in the folder counts, not only published clips, and what is not a clip is removed after 900 s. Otherwise a producer that crashes while copying leaves files that no rule ever removes.

A fixed ceiling of 2,000 published clips per workflow comes on top. It is not a setting. It bounds what a list request can cost and return when clips are very small.

**The default.** 8 GiB. The first producer writes about 2.6 GB an hour at its densest, so this is about three hours, and three times the 2.75 GB of the first stage. The JetPack 6 backend image alone is more than 20 GB, so a device that runs it has the room. The persisted stills of continuous runs default to 2 GiB.

**Where the value lives.** Two places exist for a device limit.

- *A row of `device_settings`,* where `continuous.retentionBytes` is (`src/backend/stream_ingest/settings.py`). No route or page writes those limit rows, so changing one means a shell on the device and SQL.
- *The LocalServer component configuration,* which a deployment revision merges and the engine's poller reads every 5 s (`src/backend/workflow_engine/config_overrides.py:98`).

**Chosen: `workflowClips.retentionBytes` in the component configuration.** It can be changed from the cloud without a shell and without a restart, it sits in the section that Part B extends, and it needs no database access in the clip modules. The recipes' default configuration does not list it, as it does not list `workflowTuning`, so no recipe changes. A value that is absent or invalid means the default, so a typing error can never switch the bound off.

### 1.7 The Clips section: above the Executions table, one table, one player (R8 to R10, D-6 to D-8)

**Place.** The page `DeployedWorkflowDetails.tsx` is a column of panels: registration details, the trigger panel, the continuous status panel, the Executions table (`:240-253`). A clip spans many runs, so it belongs to this page and not to a run's page.

- *Below the Executions table.* A continuous workflow's table has 50 rows that refresh every 2 s, so the section would start a screen or more down.
- *Tabs for runs and clips.* It restructures a page that five test files pin.
- *Above the Executions table, only while the workflow has a clip.*

**Chosen: above the Executions table, hidden while there is no clip.** Most workflows have no producer, and they see the page as it is today. The existing tests mock the API module, get no list, and so render no section.

**List.** A Cloudscape `Table` with `useCollection`, the pattern of the page's sibling tables (`DetectedObjectsTable.tsx`, `ListWorkflows.tsx`): the whole list is fetched, and filtering, sorting and paging happen in the browser. With about 600 bytes an entry, the ceiling of 2,000 keeps the answer near 1 MB at worst, and the first stage's 250 clips are about 150 KB. Ten rows a page, because the page also holds the Executions table. Polling every 10 s, which is how a clip that just finished appears.

**Player.** One `video` element with the browser's controls, in the section above the table. Choosing a row is the single selection of the table, and the selected row is the clip in the player.

- *A player in a modal.* It hides the list while a clip plays.
- *A `video` element per row.* Each opens a connection to the device to read its metadata.

One element means one stream from the device per page. The browser's controls give seeking, full screen and playback speed. The clip starts muted, which autoplay policies require for clips that have sound. Because the player opens above the table in which the clip was chosen, the page moves so that the picture is in view (5.3).

**Download.** The link uses `download=true`, which makes the route answer `Content-Disposition: attachment`. The `download` attribute of a link does nothing here, because the API is another origin than the UI. Tested: Chromium and Firefox save the file with its name and the record's hash through the header, and navigate to the clip with the attribute alone.

**Faces.** A column and a filter. The section's description says that the mark is the producer's statement and that the pictures of the runs are not blurred, which is the state the owner accepted for this stage.

### 1.8 The uploader as a part of its own (R15 to R19, D-11)

Three parties could upload a clip: LocalServer, the optional InferenceUploader component, or the producer. The producer has no AWS credentials by design, and the InferenceUploader is a separate component that the lab's device does not run. LocalServer has the credentials and three uploaders to follow, none of which fits a 30 MB file. The design is therefore a new module in the clip package that reads published clips from the same folder, with its own section of the same configuration key. The owner decided on 2026-12-12 that it is built in this stage (Q1).

## 2. Architecture

```mermaid
graph TD
    subgraph Producer ["Clip producer, outside LocalServer"]
        P[writes .tmp names, renames media, then record]
    end
    subgraph Disk ["/aws_dda/clips/"]
        F["workflow id / clip id .mp4 and .json"]
    end
    subgraph Backend ["LocalServer backend, src/backend"]
        STORE[workflow_engine/clips/store.py\nrecord validation, safe opens, folder view]
        MEDIA[workflow_engine/clips/media.py\nparse_range, media_response]
        RET[workflow_engine/clips/retention.py\nClipRetention thread, 60 s]
        API[workflow_engine/api.py\nGET .../clips]
        DL[endpoints/download_file.py\nGET .../clips/id/media]
        RT[workflow_engine/runtime.py\nstart block, clip_storage]
        CFG[config_overrides poller\nworkflowClips section]
        UP[workflow_engine/clips/uploader.py\nPart B, inert until configured]
    end
    subgraph UI ["Device web UI, src/frontend"]
        PANEL[ClipsPanel.tsx\nTable + one video element]
        CLIENT[WorkflowRegistrationAPI.ts\nlistRegistrationClips, registrationClipMediaUrl]
    end
    P --> F
    API --> STORE --> F
    DL --> MEDIA --> STORE
    RET --> STORE
    RT --> RET
    CFG --> RET
    CFG -.-> UP
    UP -.-> STORE
    UP -.-> S3[(Results bucket)]
    PANEL --> CLIENT
    CLIENT -->|poll 10 s| API
    PANEL -->|video src, Range requests| DL
```

Four flows, none of which touches a workflow run.

1. **Publish.** The producer writes into the folder. LocalServer learns of a clip when a list request or a retention pass reads the directory.
2. **List and play.** The panel polls the list route. The `video` element requests the media route with `Range: bytes=N-` and aborts and re-requests on every seek, which is what Chromium, Firefox and WebKit were seen to do.
3. **Bound.** Every 60 s the retention thread reads the whole Clip_Root, removes old strays, applies the ceiling and the byte bound, and records the bytes in use for the list answer.
4. **Upload,** only while it is configured. The uploader thread reads the folders, sends the newest clip that is due, records the outcome beside the clip, and looks again.

## 3. The clip folder contract (R1, R2)

This section is the text `docs/workflow-clips.md` is written from.

### 3.1 Layout and names

```
/aws_dda/clips/                         Clip_Root: dda_admin_user:dda_admin_group, 770, created by LocalServer
    <workflow id>/                      Clip_Folder: created by the publisher, named exactly as the workflow id
        <clip id>.mp4                   Media_File
        <clip id>.json                  Clip_Record, at most 8,192 bytes
        <clip id>.upload.json           Upload_State, written by the clip uploader; a part of its clip
        .<anything>                     a file being written; never listed, never served
```

- A clip id matches `[A-Za-z0-9][A-Za-z0-9_-]{0,127}` in full. Code uses `re.fullmatch`, because `$` in Python also matches before a final newline.
- A workflow id is used as it is. One that is empty, `.`, `..`, longer than 255 bytes in UTF-8, or contains `/` or NUL has no folder.

### 3.2 Publishing a clip

1. Create `<Clip_Root>/<workflow id>/` if it is absent.
2. Write the media to `.<clip id>.mp4.tmp` in that folder, then rename it to `<clip id>.mp4`.
3. Write the record to `.<clip id>.json.tmp` in that folder, then rename it to `<clip id>.json`.

The record goes last, so a clip is published at one instant: the second rename. A file is never changed after its rename. A clip is replaced by publishing under a new id.

A producer in a container gets the folder as a volume and the group as a supplementary group, for example `--group-add "$(getent group dda_admin_group | cut -d: -f3)" -v /aws_dda/clips:/clips`. It keeps no hard link to a published file: a file with a second link is not served (4.1).

### 3.3 The record

The fields, their types and limits are the table of Requirement 2.1. An example:

```json
{
  "schema": "dda.clip.v1",
  "clipId": "20261211T220510Z_pass-023_source-rate",
  "workflowId": "<workflow id>",
  "registrationId": "<workflow id>:3",
  "kind": "source-rate",
  "title": "Pass 23",
  "startTs": 1797026710000,
  "endTs": 1797026787377,
  "durationS": 77.377,
  "file": {"name": "20261211T220510Z_pass-023_source-rate.mp4", "bytes": 30180881,
           "sha256": "<64 hex characters>", "width": 1920, "height": 1080, "codec": "h264", "fps": 59.94},
  "faceBlur": true,
  "events": {"count": 2, "labels": ["crawling", "lying"]},
  "attributes": [{"label": "Speed unit", "value": "px/s"}, {"label": "Scale", "value": "assumed"}],
  "producer": {"name": "example-producer", "version": "1.0.0"}
}
```

### 3.4 What LocalServer does with the folder

It lists and serves published clips. It removes, oldest first, what exceeds the bound or the ceiling. It removes anything that is not part of a published clip once neither its content nor its directory entry has changed for 900 s. While the upload is configured, the clip uploader writes the upload state of a clip beside it. LocalServer writes nothing else there.

## 4. Backend

All new code is in the new package `src/backend/workflow_engine/clips/`. `store.py` and `retention.py` import only the standard library. `media.py` adds `starlette` and `anyio`. `uploader.py` imports the standard library, the store and `workflow_engine.s3_bucket_owner`, and `boto3` only when it uploads. Every file carries the repository's licence header.

### 4.1 `clips/store.py`: records, safe opens, the view of a folder (R2, R3, R5)

```python
CLIPS_ROOT = "/aws_dda/clips"
RECORD_SCHEMA = "dda.clip.v1"
MEDIA_SUFFIX, RECORD_SUFFIX = ".mp4", ".json"
MAX_RECORD_BYTES = 8192
MAX_CLIPS_PER_WORKFLOW = 2000
MAX_TIMESTAMP_MS = 9_999_999_999_999
STATE_SCHEMA, STATE_SUFFIX = "dda.clip.upload.v1", ".upload.json"
MAX_STATE_BYTES = 1024
UPLOAD_STATES = ("pending", "uploaded", "failed", "skipped")

def is_clip_id(value) -> bool
def is_kind(value) -> bool
def is_folder_name(value) -> bool
def parse_record(raw: bytes, workflow_id: str, clip_id: str) -> Tuple[Optional[dict], Optional[str]]
def upload_state(state, updated_at_ms, reason=None, attempts=0, uploaded_at_ms=None) -> dict
def parse_upload_state(raw: bytes) -> Optional[dict]

@dataclass(frozen=True)
class Clip:        clip_id, record, start_ts, record_bytes, media_bytes, published_at_ms, upload, upload_bytes
@dataclass(frozen=True)
class Stray:       name, bytes, changed_at, is_dir
@dataclass(frozen=True)
class FolderView:  workflow_id, clips (newest first), skipped, strays, bytes, changed_at
@dataclass(frozen=True)
class RootView:    folders (names), strays, exists
@dataclass(frozen=True)
class OpenMedia:   fd, size, etag

class ClipStore:
    def __init__(self, root: str = CLIPS_ROOT)
    def ensure_root(self) -> bool
    def root_view(self) -> RootView
    def view(self, workflow_id: str) -> Optional[FolderView]
    def open_media(self, workflow_id: str, clip_id: str) -> Optional[OpenMedia]
    def write_upload_state(self, workflow_id: str, clip_id: str, document: dict) -> bool
    def remove_clip(self, workflow_id: str, clip: Clip) -> int
    def remove_stray(self, workflow_id: Optional[str], stray: Stray) -> int
    def remove_folder_if_empty(self, workflow_id: str) -> bool

def get_store() -> ClipStore
def set_store(store: Optional[ClipStore]) -> None      # tests
```

`Clip.upload` is the clip's parsed upload state, or `None`, and `Clip.bytes` the bytes of its two or three files.

**`parse_record`** returns the record reduced to the fields of Requirement 2.1, or a reason code. It never raises. The codes are `too_large`, `not_utf8`, `not_json`, `not_object`, `schema`, `clip_id`, `workflow_id`, `times`, `duration`, `file`, `registration_id`, `kind`, `title`, `face_blur`, `events`, `attributes`, `producer` and `control_character`. Details that matter:

- `json.loads` gets a `parse_constant` that raises, so `NaN` and `Infinity` are `not_json`.
- A whole number is an `int` that is not a `bool`. A number is an `int` or a finite `float` that is not a `bool`.
- `registrationId`, when present, starts with the workflow id and a colon.
- A control character is any of U+0000 to U+001F and U+007F, in any string that is kept.
- `endTs` is at most `MAX_TIMESTAMP_MS`, which has 13 digits: the width of a time in the Portal's index keys, and within what a browser's `Date` can show. A larger value is `times`.
- A kept string with an unpaired surrogate is `not_utf8`. `json.loads` accepts `"\ud800"`, and the list route could not write such a string as UTF-8, so it would answer 500.

**Opening without following a link.** Every access goes through directory descriptors:

1. `os.open(root, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)`.
2. `os.open(workflow_id, the same flags, dir_fd=root_fd)`.
3. `os.open(name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, dir_fd=folder_fd)`, then `os.fstat` on the descriptor.

A link at any of the three steps makes `open` fail, and the entry counts as absent. `O_NONBLOCK` keeps a FIFO named like a clip from blocking the open. The checks of Requirement 5.3, a regular file with `st_nlink == 1`, are made on the descriptor that is then read, so nothing can be swapped between the check and the read. The link count rule covers a device where hard links to files of other owners are allowed.

**`view(workflow_id)`** is what the list route and the retention pass share. It returns `None` when the id has no folder or the folder cannot be opened as a directory. Otherwise:

1. One `os.scandir(folder_fd)`, with `entry.stat(follow_symlinks=False)` for each entry.
2. For each name `<id>.json` whose `<id>` is a clip id: the entry must be a regular file with one link and at most 8,192 bytes. The record is taken from the cache when the entry's `(st_ino, st_mtime_ns, st_size)` equals the cached key, and otherwise read (at most 8,193 bytes) and parsed. The reason codes for the record file itself are `record_not_regular`, `record_links`, `too_large`, which is decided from the file's size without a read, and `record_unreadable`.
3. The media entry `<id>.mp4` of the same scan must be a regular file with one link and `st_size == record["file"]["bytes"]`. The reason codes here are `media_missing`, `media_not_regular`, `media_links` and `media_size`.
4. A record that passes steps 2 and 3 gives a `Clip`. One that does not adds 1 to `skipped`, and its files become strays.
5. Every other entry is a stray: names that begin with `.`, a media file without a record, any other name, links and subdirectories. `changed_at` is `max(st_mtime, st_ctime)`. The inode change time counts because a file that a tool moved into the folder keeps its old modification time, and it must not be taken for an abandoned file in the instant between the two renames of 3.2.
6. `clips` is sorted by `(start_ts, clip_id)` descending. `bytes` is the sum of the sizes of everything seen, with a subdirectory walked through descriptors, to a depth of 16.

**Two races that `view` tolerates.** Both come from reading a directory while it changes.

- A clip is published during the scan. The scan can pass the place of the media before the media is renamed into it and still meet the record, which is renamed later. So when the scan did not show the media of a valid record, the media is looked up once by its name, without following a link, before the record counts as `media_missing`.
- A record vanishes between the scan and its open, because a retention pass removed the clip. It is neither counted in `skipped` nor reported as a stray.

**`root_view()`** reads the root once. A directory whose name can be a workflow id is a clip folder. Everything else directly under the root is a stray, also a directory whose name cannot be a workflow id.

**The record cache** is a dictionary per workflow id, from clip id to `(key, record or None, reason, warned)`, replaced after each view by the entries that view saw, under one lock. File reads happen outside the lock. Its size is the number of record files in the folder, which the ceiling and the removal of strays bound. The WARNING of Requirement 2.3 is logged when an entry with a reason is first cached, so once per version of a file. The media checks of step 3 are not cached. Their WARNING is also logged once per version of the record.

**`open_media(workflow_id, clip_id)`** does not scan. It validates both names, opens the folder, reads and validates this clip's record through the cache, opens `<clip id>.mp4` as above, and requires a regular file with one link whose size equals the record's. It returns the descriptor, the size and the entity tag `"<st_mtime_ns in hex>-<st_size in hex>"`, or `None`. The caller owns the descriptor.

**The upload state** (Requirement 18.1) is the third file of a clip, `<clip id>.upload.json`, at most 1,024 bytes: `{"schema": "dda.clip.upload.v1", "state", "reason", "attempts", "uploadedAt", "updatedAt"}`. `attempts` is the number of tries of the clip's two objects so far, over all rounds.

- `view` takes it as a part of its clip when it lies beside a published clip and is a regular file with one link of at most 1,024 bytes. Its bytes count with the clip (`Clip.upload_bytes`, `Clip.bytes`), and it is not a stray, whatever it holds and whether or not the uploader is configured. A file of that name that is a link, has a second link, is a directory or is larger stays a stray, and so does one without a published clip.
- `parse_upload_state` reduces its content to the six fields, typed and bounded as a record's are, or gives `None`: a publisher of the folder's group can write such a file too. The parsed state is `Clip.upload`. It is cached with the record, keyed by the state file's `(st_ino, st_mtime_ns, st_size)`, so a version of the file is read once.
- `write_upload_state` is the one function that writes under the clip root. It accepts only a document that `parse_upload_state` accepts, writes it to `.<clip id>.upload.json.tmp` through the folder's descriptor with `O_CREAT | O_EXCL | O_NOFOLLOW`, gives the file the folder's owner and group where that is permitted, and renames it. It returns `False` and writes nothing when the clip's record or its folder is gone.

**Removal.** `remove_clip` unlinks the record first, so the clip stops being published at once, then the media, and its upload state last, all relative to the folder descriptor. `remove_stray` unlinks a file or a link, and removes a directory with a small recursive function over descriptors, because `shutil.rmtree` takes `dir_fd` only from Python 3.11. Every function returns the bytes it freed and lets `OSError` reach the retention pass, which counts it.

**`ensure_root`** does nothing when the root already opens as a directory. When no entry of that name exists, it creates the root with `os.mkdir(root, 0o770)`, which creates that one directory and never a parent: `/aws_dda` exists on a device, and on any other machine the feature stays inert and creates nothing. It then imports `utils.dda_user_management_utils` lazily and calls `create_dda_user_directory(root)`, which sets `dda_admin_user:dda_admin_group` and mode 770 on the directory. Where that fails, the directory stays as root made it, a WARNING says so, and the component's start script sets owner and mode at the next start. A path that exists as anything but a directory is left alone. A root that is not available is reported with one ERROR per store, however often the function is called. It returns whether the root can be opened as a directory without following a link.

### 4.2 `clips/media.py`: ranges and the response (R4, R5.6, R11.1)

```python
MEDIA_TYPE = "video/mp4"
CHUNK_BYTES = 262144
MAX_ACTIVE_STREAMS = 16
UNSATISFIABLE = object()
CACHE_CONTROL = "private, no-store"
RETRY_AFTER_S = 2
BUSY_WARNING_INTERVAL_S = 60.0

def parse_range(header: Optional[str], size: int)        # None | UNSATISFIABLE | (first, last)
def media_response(workflow_id: str, clip_id: str, range_header: Optional[str],
                   if_range: Optional[str], download: bool = False,
                   store: Optional[ClipStore] = None) -> Optional[Response]
def active_streams() -> int
```

**`parse_range`** accepts exactly `bytes=<first>-<last>`, `bytes=<first>-` and `bytes=-<length>`, each number of 1 to 18 digits, with no space and no comma. The whole header value must have that form (`fullmatch`, nothing stripped).

| Header | Result |
|---|---|
| absent, another unit, several ranges, malformed, `<last>` below `<first>`, `bytes=-` | `None`: the whole file, which RFC 9110 section 14.2 allows |
| `bytes=-0`, or `<first>` at or past the size | `UNSATISFIABLE` |
| `bytes=-<length>` | the last `<length>` bytes, or the whole file when it is shorter |
| `bytes=<first>-` and `bytes=<first>-<last>` | `(first, min(last, size - 1))` |

**`media_response`**:

1. `store.open_media(...)`. `None` gives `None`, and the route answers 404.
2. Headers of every answer: `Accept-Ranges: bytes`, the `ETag`, `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`, and `Content-Disposition`, which is `inline` or `attachment; filename="<clip id>.mp4"`. The file name is the validated clip id, never a value of the record.
3. The range is parsed. With an `If-Range` header that differs from the entity tag the range is dropped. An `If-Range` date never equals an entity tag, so it also means the whole file.
4. `UNSATISFIABLE`: the descriptor is closed and a `Response` with status 416 and `Content-Range: bytes */<size>` is returned.
5. A stream slot is taken. If 16 are in use, the descriptor is closed and a `JSONResponse` with status 503, `Retry-After: 2` and the body `{"message": ...}` is returned.
6. Otherwise a `_ClipStream` with status 200 or 206, `Content-Length`, and for 206 `Content-Range`.

Statuses 416 and 503 are returned and not raised, because the application's handler for `HTTPException` drops the exception's headers (`src/backend/exceptions/handlers/exception_handlers.py:95-100`).

**`_ClipStream`** is a subclass of `StreamingResponse`.

- Its body is an async generator that calls `os.pread(fd, min(CHUNK_BYTES, remaining), offset)` through `anyio.to_thread.run_sync` and yields the piece. `pread` keeps no file position, and the read runs on a worker thread.
- The descriptor and the stream slot belong to a `_Lease`. Its `release` closes the descriptor and gives the slot back once, however often it is called, and its `read` holds a lock, so the descriptor is never closed, and its number reused, under a read.
- Its `__call__` wraps the parent's in `try` and `finally`, and the `finally` releases the lease. A `weakref.finalize` on the response does the same if the response object is dropped without being called. The generator holds the lease and not the response, so the finalizer runs as soon as the last reference to the response goes.
- If `pread` returns nothing before the range is complete, the file shrank, which the contract forbids. The generator logs a WARNING and ends, the server finds the body shorter than `Content-Length` and closes the connection. An `OSError` of a read ends the answer the same way.

A store that raises is a 404 and an ERROR with the traceback, never a 500. A request that is refused for want of a slot is reported with one WARNING a minute at most.

**Why 256 KiB and why 16.** Measured with the device API's middleware and the JetPack 6 image's versions on a development machine: with 256 KiB pieces one reader gets 124 MB/s, and 16 readers at once keep the largest event-loop delay at 24 ms and a stand-in for the engine at 91 % of its idle rate. The three sizes were compared in a run without the function middleware: one reader got 60, 156 and 351 MB/s with pieces of 64 KiB, 256 KiB and 1 MiB, and with 16 readers the largest event-loop delay was 12, 17 and 24 ms. 256 KiB takes most of the throughput for a small part of the delay. Sixteen is the load that was measured, and far above what one page with one player asks for.

**No-store.** Clips show people. The header keeps them out of a browser's disk cache on a shared station computer. Seeking was tested with it in all three engines.

### 4.3 `clips/retention.py`: the bound (R7)

```python
CONFIG_KEY = "workflowClips"
RETENTION_BYTES_KEY = "retentionBytes"
DEFAULT_RETENTION_BYTES = 8 * 1024 ** 3
MIN_RETENTION_BYTES, MAX_RETENTION_BYTES = 64 * 1024 ** 2, 1024 ** 4
SWEEP_INTERVAL_S = 60.0
FIRST_PASS_WAIT_S = 60.0
STRAY_GRACE_S = 900.0
THREAD_NAME = "clip-folder-retention"

def retention_bytes_from(configuration) -> Tuple[int, Optional[str]]     # value, warning text or None

@dataclass(frozen=True)
class SweepResult: removed_clips, removed_strays, removed_bytes, used_bytes, limit_bytes, errors

class ClipRetention:
    def __init__(self, store=None, clock=time.time, interval_s=SWEEP_INTERVAL_S, grace_s=STRAY_GRACE_S)
    def on_configuration(self, configuration) -> None
    def sweep_once(self) -> SweepResult
    def usage(self) -> dict                    # {"limitBytes": int, "usedBytes": int or None}
    def start(self, wait_for_configuration: bool = True) -> None
    def stop(self) -> None
```

**The setting.** `on_configuration` is a listener of the engine's configuration poller, which calls it with the raw component configuration after every good read. `retention_bytes_from` takes `configuration["workflowClips"]["retentionBytes"]`. It accepts an `int`, a `float` with a whole value, or a string of 1 to 13 digits, because the nucleus may hand a number back in either form, and requires 67,108,864 to 1,099,511,627,776. Anything absent gives the default without a message. Anything else gives the default with a WARNING that names the value, logged once per distinct value. The value is kept under a lock and read by the next pass. A bound that differs from the one in force is logged with one INFO line.

**One pass, `sweep_once`:**

1. `store.ensure_root()`, which recreates a root that was deleted.
2. `store.root_view()`, then `store.view(name)` for every folder.
3. Remove every stray, in the root and in the folders, whose `changed_at` is more than 900 s before now.
4. In each folder with more than 2,000 clips, remove the oldest until 2,000 remain.
5. Add up the bytes that are left. While the sum is above the limit and a clip is left, remove the clip with the lowest `(start_ts, clip_id)` over all folders. A clip's upload state counts with the clip and goes with it.
6. Remove every folder that the pass found empty and unchanged for 900 s. A folder that this pass emptied has just changed, so it waits for a later pass.
7. Keep the sum for `usage()`. If anything was removed, log one INFO line with the numbers of clips and strays and their bytes. If removals failed, log one ERROR line with their number and the first error.

Each removal is in its own `try`. An `OSError` is counted and the pass goes on. The thread's loop catches everything else, logs it with the traceback and waits for the next interval.

**The thread** is a daemon named `clip-folder-retention`. Its first pass waits for the first call of `on_configuration`, for at most 60 s, and a pass follows every 60 s. The wait matters after a restart of a device whose bound was raised above the default: a pass with the default would remove clips that the configured bound keeps. Without a poller the thread does not wait. It is not a housekeeping task of the run retention, because that thread starts only with the first continuous workflow (`run_retention.py`), and clips can exist without one.

**Removing a clip that is being served** is safe on Linux: the response holds the descriptor, the unlinked file keeps its data until the descriptor is closed, and the next request finds no record.

### 4.4 The routes (R3, R4, R6)

**`src/backend/workflow_engine/api.py`**, after the executions route:

```python
CLIPS_LIMIT_MIN = 1
CLIPS_LIMIT_MAX = CLIPS_LIMIT_DEFAULT = clip_store.MAX_CLIPS_PER_WORKFLOW

@router.get("/workflows/registrations/{registration_id}/clips")
def list_registration_clips(registration_id: str, limit: int = CLIPS_LIMIT_DEFAULT,
                            db: Session = Depends(get_db)) -> dict:
    registration = _get_registration_or_404(registration_id, db)
    view = _clip_folder_view(registration.workflow_id)
    clips = view.clips if view is not None else ()
    bounded_limit = max(CLIPS_LIMIT_MIN, min(limit, CLIPS_LIMIT_MAX))
    listed = clips[:bounded_limit]
    return {
        "workflowId": registration.workflow_id,
        "total": len(clips),
        "clips": [clip_to_dict(clip, upload)
                  for clip, upload in zip(listed, _clip_uploads(listed))],
        "skipped": view.skipped if view is not None else 0,
        "storage": _clip_storage(),
    }
```

`clip_to_dict(clip, upload=None)` returns the record without `schema` and `workflowId`, plus `publishedAt`, and `upload` when it is given one. The route is a plain `def`, so it runs in the thread pool like its neighbours. `limit` is clamped as the executions route clamps its own (`api.py:270-272`).

The three reads are contained, so that nothing in a clip folder, no fault of the housekeeping and no fault of the uploader makes the route answer 500. `_clip_folder_view` is `clip_store.get_store().view(...)`, and gives `None`, so an empty list, with an ERROR and the traceback when the store raises. `_clip_storage` is `runtime.clip_storage()`, and gives `None` when that raises. The UI's type allows `storage: null`. `_clip_uploads` is `runtime.clip_uploads(listed)`: one `upload` object per listed clip while the uploader is configured (section 6), and `None` for each otherwise, also when the uploader raises or answers anything but a list of that length. The route imports no uploader: it asks the runtime, as for the storage.

**`src/backend/endpoints/download_file.py`**, after the node-image route:

```python
@unauthenticated_router.get("/workflows/registrations/{registration_id}/clips/{clip_id}/media")
def load_workflow_clip_media(registration_id: str, clip_id: str, request: Request,
                             download: bool = False, token: str = None,
                             db: Session = Depends(get_db)):
    validate_token_in_query_param(token)
    registration = db.get(WorkflowRegistration, registration_id)
    workflow_id = registration.workflow_id if registration is not None else None
    db.close()
    response = None
    if workflow_id is not None:
        response = clip_media.media_response(
            workflow_id, clip_id,
            request.headers.get("range"), request.headers.get("if-range"), download=download)
    if response is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail="Clip not found")
    return response
```

**The session is closed before the answer starts** (Requirement 4.12). The two framework generations end a `yield` dependency at different moments. Tested with 16 answers held open, with the session left to the framework: under FastAPI 0.109.2 none of them kept a connection of the database pool, and under FastAPI 0.162.5 each kept one until the answer ended. A browser holds a clip answer for as long as it plays or pauses the clip, and the pool has 5 connections and 10 more on demand. So under FastAPI 0.162.5 the list route, and every other route that reads the database, answered 500 after the pool's wait of 30 s. The route therefore reads the workflow id, closes the session, and only then builds the answer. `get_db` closes the session again when the dependency ends, which does nothing.

The file gains three imports: `Request` from `fastapi`, `WorkflowRegistration` beside `WorkflowExecution`, and `from workflow_engine.clips import media as clip_media`. The token is checked first, as in the image routes, so a request without a valid credential reads neither the database nor a file. The three kinds of "not found" share one message. The route is registered for `GET` only, so another method gets 405 from the framework.

### 4.5 Start-up wiring (R1.2, R7.4, R11.3)

`src/backend/workflow_engine/runtime.py` gains a helper and a block in `start_workflow_engine`, after the block that starts the configuration poller (`:147`):

```python
_clip_retention = None

def _start_clip_folder(overrides_config):
    from workflow_engine.clips.retention import ClipRetention
    from workflow_engine.clips.store import get_store
    get_store().ensure_root()
    retention = ClipRetention()
    if overrides_config is not None:
        overrides_config.add_listener(retention.on_configuration)
    retention.start(wait_for_configuration=overrides_config is not None)
    return retention

def clip_storage() -> dict:
    retention = _clip_retention
    if retention is None:
        from workflow_engine.clips import retention as clip_retention
        return {"limitBytes": clip_retention.DEFAULT_RETENTION_BYTES, "usedBytes": None}
    return retention.usage()

_clip_upload_reconciler = None

def _start_clip_upload(overrides_config):      # called last by _start_clip_folder
    ...                                        # None without a poller; contained
    from workflow_engine.clips.uploader import ClipUploadReconciler
    reconciler = ClipUploadReconciler()
    overrides_config.add_listener(reconciler.on_configuration)
    _clip_upload_reconciler = reconciler

def clip_uploads(clips):                       # for the list route; None while not configured
    reconciler = _clip_upload_reconciler
    return None if reconciler is None else reconciler.describe(clips)
```

The block calls `_start_clip_folder` inside its own `try`, as every block of that function does, and logs with the traceback on failure: "Clip folder housekeeping could not start; clips are listed and played, and the folder is not bounded". The listener is added after the poller's first read, so it gets the configuration at the next read, at most 5 s later, and the first pass waits for it. Without a poller the default applies.

`_start_clip_folder` calls `_start_clip_upload` last, after the housekeeping thread has started. That step imports the uploader, makes a `ClipUploadReconciler` and adds it as the poller's second listener. It starts no thread and makes no client: the reconciler has no uploader until a read of the configuration gives it a section that is switched on, complete and valid (section 6). Without a poller nothing could switch the upload on, so there is no reconciler. The step is contained in its own `try`: if the module cannot be imported or the listener cannot be added, one ERROR with the traceback says "The clip uploader could not be set up; no clip is uploaded, and clips are listed and played as before", and the housekeeping runs as it does without it. A second start stops the reconciler of the start before.

Nothing else starts. The routes need no start-up: they read the folder when they are called.

## 5. Device web UI

### 5.1 `src/frontend/src/api/WorkflowRegistrationAPI.ts` (additions)

```ts
export interface WorkflowClipFile { name: string; bytes: number; sha256: string;
  width?: number; height?: number; codec?: string; fps?: number; }
export interface WorkflowClipUpload {
  state: "pending" | "uploaded" | "failed" | "skipped"; reason?: string; uploadedAt: number | null; }
export interface WorkflowClip {
  clipId: string; startTs: number; endTs: number; durationS: number; file: WorkflowClipFile;
  registrationId?: string; kind?: string; title?: string; faceBlur?: boolean | null;
  events?: { count?: number; labels?: string[] };
  attributes?: { label: string; value: string }[];
  producer?: { name?: string; version?: string };
  publishedAt: number;
  upload?: WorkflowClipUpload;                 // only while the device's uploader is configured
}
export interface WorkflowClipList {
  workflowId: string; total: number; clips: WorkflowClip[]; skipped: number;
  storage: { limitBytes: number; usedBytes: number | null } | null;
}
export async function listRegistrationClips(id: string): Promise<WorkflowClipList>
export function registrationClipMediaUrl(id: string, clipId: string,
  options?: { token?: string; download?: boolean }): string
```

`listRegistrationClips` is an axios `GET` of `${REGISTRATIONS_ENDPOINT}/${id}/clips`. `registrationClipMediaUrl` builds `${REGISTRATIONS_ENDPOINT}/${id}/clips/${encodeURIComponent(clipId)}/media` and adds `download=true` and `token` with `URLSearchParams`, as `workflowExecutionNodeImageUrl` does (`:462-503`).

### 5.2 `src/frontend/src/components/deployed-workflow/clips.ts` (pure helpers)

```ts
export type FacesMark = "blurred" | "not-blurred" | "not-stated";
export function facesMark(clip: WorkflowClip): FacesMark
export function facesIndicator(mark: FacesMark): { type: "success" | "warning" | "pending"; text: string }
export function formatClipLength(seconds: number): string        // 8 -> "0:08", 77.4 -> "1:17", 3725 -> "1:02:05"
export function formatClipBytes(bytes: number): string           // "428 KB", "11.8 MB", "8.0 GB"
export function clipLabel(clip: WorkflowClip): string            // title, else clipId
export function clipVersion(clip: WorkflowClip): string          // after the last ":" of registrationId, else "-"
export function flaggedText(clip: WorkflowClip): string          // "-", "0", "2 (crawling, lying)"
export function clipKindName(kind: string | undefined): string  // "source-rate" -> "Every frame"; a kind without a name as it is; "-" without a kind
export function clipKinds(clips: WorkflowClip[]): string[]       // distinct, in the order of their names
export function filterClips(clips: WorkflowClip[], filter: { kind: string | null; faces: FacesMark | null }): WorkflowClip[]
export function clipMatchesText(clip: WorkflowClip, text: string): boolean
export function clipsCarryUpload(clips: WorkflowClip[]): boolean
export function uploadIndicator(upload: WorkflowClipUpload): { type: "success" | "pending" | "error" | "stopped" | "info"; text: string }
export function uploadReasonText(upload: WorkflowClipUpload): string
```

`facesMark` is `blurred` for `true`, `not-blurred` for `false` and `not-stated` for anything else. The texts are Blurred, Not blurred and Not stated. `uploadIndicator` gives Uploaded, Pending, Failed and Skipped, and shows a state it does not know as the device sent it. `uploadReasonText` spells out the device's own reasons (`too_old`: older than the upload window; `face_blur`: not marked as blurred; `kind`: its kind is not uploaded; `too_large`: larger than the upload limit; `sha256_mismatch`: the file differs from its record) and gives any other reason, such as `AccessDenied (PutObject)`, as it is. The module has no React import, as `presentation.ts` and `detections.ts` beside it.

`clipKindName` gives what the section shows for a `kind` (Requirement 8.8):

| `kind` | Name |
|---|---|
| `source-rate` | Every frame |
| `analyzed` | Analyzed frames |
| `source-rate-event` | Flagged moment, every frame |
| `analyzed-event` | Flagged moment, analyzed frames |

- They are the four kinds the first producer writes: a clip with every frame of its source, a clip of the frames the workflow analyzed, and a clip around one flagged interval, cut from the one or the other.
- A kind that is not in the table is shown as the record has it, as `uploadIndicator` shows a state it does not know. A record without a kind shows `-`.
- `clipKinds` orders the kinds by these names, which is the order of the filter's choices.
- `clipMatchesText` looks in the name as well as in the kind, so that a user finds a clip by the words the table shows and by the label of its record.
- `filterClips` and the value of a choice of the filter stay the record's kind.
- The names are in this module alone. The record, the list route and the uploader's `kinds` keep the label (1.3).

### 5.3 `src/frontend/src/components/deployed-workflow/details/ClipsPanel.tsx`

```tsx
export const CLIPS_POLL_INTERVAL_MS = 10000;
export const CLIPS_PAGE_SIZE = 10;
export const clipsQueryKey = (registrationId: string) => ["listRegistrationClips", registrationId];
export const CLIP_REMOVED_MESSAGE: string;
export const CLIP_NOT_PLAYABLE_MESSAGE: string;
export function ClipPlayer(props): JSX.Element
export default function ClipsPanel({ registrationId }: { registrationId: string }): JSX.Element | null
```

Test ids: `clips-section` on the section, `clip-player` and `clip-video` in the player, `clips-kind-filter` and `clips-faces-filter` on the two selects.

**Two components in the file.**

- `ClipsPanel` only runs the query: `useQuery({ queryKey, queryFn: async () => (await listRegistrationClips(registrationId)) ?? null, refetchInterval: CLIPS_POLL_INTERVAL_MS, retry: false })`. While there is no data it renders nothing. A failed request keeps the last data, which is react-query's behaviour, and renders nothing if there never was any. Polling stops while the page is in the background, which is react-query's default.
- `ClipsSection`, which it renders once there is data, holds the state: the selected clip, whether its `video` element reported an error, the kind filter and the faces filter. It renders nothing while the list is empty and no clip is selected.

**The token** for the media address (Requirement 9.1) is the token of whichever sign-in is on. `useAuth()` gives the token of the token sign-in and `authEnabled`, which says whether that sign-in is on. While it is off, the token is the one of the local login's stored session, `loadStoredSession()?.token` of `components/auth/localSession.ts`, and there is none while no session is stored. The device API accepts either as the `token` query parameter (`authorize_credential`). Revision 1 passed the token only while `authEnabled` is true, as `RunResults.tsx` does. On a device with the local login on and the token sign-in off that leaves the address without a credential, and the media route answers 401.

The split matters for the existing tests of the page. They mock the API module, and the test runner resets mocks before each test, so `listRegistrationClips` returns `undefined`, the query function turns that into `null`, and `ClipsSection`, the only component that needs the authentication context, is never mounted.

**The section** is a Cloudscape `Container` with the header Clips, a counter and a description.

- **Counter:** `(N)`, or `(matching/N)` while a filter is set.
- **Description:** "Clips published for this workflow on this device. The device keeps up to *limit* of clips for all workflows and removes the oldest first (*used* in use). Faces shows what a clip's producer recorded. The pictures of this workflow's runs are not blurred." The part in brackets shows when `usedBytes` is known. When `total` is larger than the number of clips returned, a sentence gives both numbers. While the list has the Cloud column, a last sentence says "Cloud shows whether this device uploaded a clip."
- **Player:** shown while a clip is selected (below).
- **Table:** `variant="embedded"`, `trackBy="clipId"`, `selectionType="single"`. The selected item is the clip in the player, `onSelectionChange` and `onRowClick` set it. Items come from `filterClips` and then `useCollection` with `filtering.filteringFunction = clipMatchesText`, `pagination.pageSize = CLIPS_PAGE_SIZE` and a default sorting on Started, descending.
- **Filter slot:** a `TextFilter`, a `Select` of kinds (Any kind, then `clipKinds`, each labelled with `clipKindName`) and a `Select` of faces marks (Any faces mark, Blurred, Not blurred, Not stated).
- **Empty states:** `EmptyTable` with "No clips match" when a filter leaves nothing, and with "No clips" when the list is empty while a clip is open in the player.

| Column | Cell | Sortable |
|---|---|---|
| Started *(UTC offset)* | `format(startTs, DATE_SECOND_WITHOUT_TZ)` | yes, by `startTs` |
| Clip | `clipLabel` | no |
| Kind | `clipKindName(kind)` | no |
| Length | `formatClipLength(durationS)` | yes |
| Flagged | `flaggedText` | no |
| Faces | `StatusIndicator` from `facesIndicator` | no |
| Cloud, only while an entry of the list has `upload` (Requirement 18.3) | a `StatusIndicator` from `uploadIndicator` that does not wrap, with `uploadReasonText` on a line of its own under it when there is a reason; `-` for a clip without `upload` | no |
| Version | `clipVersion` | no |
| Size | `formatClipBytes(file.bytes)` | yes |
| Actions | a `Link` Download to `registrationClipMediaUrl(..., { token, download: true })`, in a `span` that stops the click, so that saving a clip does not choose its row | no |

Faces and Size have a minimum width, 120 and 95 px, because a status indicator breaks inside a word in a narrower column. The other columns have none: with a minimum width on every column the table scrolled sideways in a window of 1440 px.

**The Cloud column** stands beside Faces: the two marks that say how a clip of people is handled. Its indicator has `wrapText={false}`, so a state is never broken inside a word.

**The Actions column is sticky.** The table has `stickyColumns={{ last: 1 }}`, with the Cloud column and without it (Requirement 8.9).

- Where the table fits its place, this changes nothing.
- Where the table is wider, it scrolls sideways inside the section, as a Cloudscape table does, and does not make the page wider than the window. The Actions column with the Download links stays in view, and the columns before it scroll under it.
- Until revision 5 the column was sticky only while the Cloud column showed. In a window of 1280 px the Download links of a device without uploads then scrolled out of view.
- Cloudscape decides when the column is sticky: while the table is wider than its place and that place is wider than the column, 148 px and the table's padding together. The Actions column is 106 to 107 px wide, and the padding is 0 px. Measured with nine columns: the column is sticky in windows of 1024, 768 and 480 px, where the table's place is 624, 368 and 400 px. In a window of 320 px the place is 240 px, the column is not sticky, and the Download links scroll with the table (section 16). Requirement 8.9 leaves that case out.
- Cloudscape works it out again when the table or its place changes size. A page opened in a narrow window has the column sticky from the start. After a window is made narrower while the page is open, Chromium and Firefox have it within about 0.1 s. In the WebKit build of the test it came later: within 0.3 s while the check asked the page for animation frames, and between 31 ms and 5.8 s while the check only read the page. Until then the links are out of view (section 16). Safari was not tested.

**The table's width,** measured in Chromium, Firefox and WebKit with the navigation open and the kinds shown by their names (section 16). The columns take their widths from what the rows of the page hold, so the figures are those of the two clip folders of the checks:

- **1440 px.** The nine columns of a device without uploads fit. The ten columns are 86 to 110 px wider than their place.
- **1920 px.** All ten columns fit.
- **1280 px.** The nine columns are 134 to 145 px wider than their place, and the ten columns 246 to 270 px. In both cases the Download link of every row is in view and can be clicked without scrolling sideways.

**`ClipPlayer`** renders:

```tsx
<video key={clip.clipId} ref={videoRef} data-testid="clip-video"
       controls muted playsInline preload="metadata" onLoadedMetadata={startClip}
       src={registrationClipMediaUrl(registrationId, clip.clipId, { token })}
       aria-label={`Clip ${clipLabel(clip)}`} onError={onError}
       style={{ display: "block", width: "100%", maxHeight: "70vh",
                aspectRatio: pictureAspectRatio(clip), background: "#000",
                scrollMarginTop: "96px", scrollMarginBottom: "16px" }} />
```

- `key` makes React replace the element when another clip is chosen, so the old request is dropped. `token` is the section's token, above.
- **The component starts the clip, not the `autoplay` attribute.** `startClip` calls `play()` when the element reports `loadedmetadata`, and ignores a refusal, which leaves the start to the browser's play control. The element is muted, so a script may start it. Tested with the built media route, six ways of starting a clip in the three engines: Chromium and Firefox play with all six. The WebKit build of the test plays only when `play()` is called after the metadata has loaded and the element has no `autoplay` attribute. With the attribute it begins before it has the metadata and stops after the first frames (§16).
- **The picture is brought into view.** The player opens above the table in which the clip was chosen. Measured in Chromium, Firefox and WebKit, in windows of 1440x900 and 1280x720: without help, 131 to 361 px of the picture's height lie outside the window after a row is chosen. So an effect that follows the chosen clip calls `scrollIntoView({ block: "nearest" })` on the element, which moves the page by the least amount, and the element's scroll margins leave room for the player's heading above it. A refresh of the list does not move the page.
- **The box has the picture's shape from the start:** `aspect-ratio: auto <width> / <height>` from the record, and `auto 16 / 9` for a record without a picture size. Otherwise the box grows when the browser has read the file, after the page was moved, and the picture's lower edge slips out of the window again. `auto` lets the file's own shape take over once it is known.
- Under the video a `ColumnLayout` shows started, length, kind by its name, faces, version, picture size with codec and frame rate, file size, flagged labels, the producer, the state of the upload when the clip has `upload`, and the attributes as label and value. Every string is a React text child.
- Two buttons: Download, a `Button` whose `href` is the address of the table's link, and Close, which clears the selection.
- When `onError` fires, an `Alert` takes the place of the `video` element, which Requirement 9.5 asks for (revision 1 put it above the element): "This clip is no longer on the device. It was removed to keep the clip folder within its bound." when the clip id is not in the current list, and otherwise "This clip cannot be played in this browser. You can download it instead." Choosing the clip in the table again renders the element again, so it loads again.
- The section keeps the selected clip object, so the player still has its details after a refresh no longer lists it.

### 5.4 `DeployedWorkflowDetails.tsx`

One import and one element, between the continuous status panel and the `Table` that starts at `:253`: `<ClipsPanel registrationId={registrationId} />`. Nothing else in the file changes.

## 6. Part B: the clip uploader (R15 to R19)

Built in this stage by the owner's decision of 2026-12-12 (Q1). Part A is the same with it absent, off, on or failing.

**Module** `src/backend/workflow_engine/clips/uploader.py`. At import it needs the standard library, the clip store and `workflow_engine.s3_bucket_owner`. `boto3` and `botocore` are imported by the two default factories, so at the first upload, as `tuning/sample_export.py` imports them.

```python
CONFIG_KEY, UPLOAD_KEY = "workflowClips", "upload"
THREAD_NAME = "clip-uploader"
SCAN_INTERVAL_S = 30.0
ATTEMPT_WAITS_S = (5.0, 30.0, 120.0)
RETRY_INTERVAL_S = 900.0
SUMMARY_INTERVAL_S = 600.0
PART_BYTES = 8 * 1024 ** 2
BANDWIDTH_SHARE = 0.9

@dataclass(frozen=True)
class UploadConfig:  bucket, prefix, bucket_owner, kinds, require_face_blur, max_age_hours, max_clip_bytes, max_bytes_per_second
    def from_component_configuration(cls, configuration) -> Optional["UploadConfig"]
    def owner_args(self) -> Dict[str, str]
    def unselected_reason(self, record, now_ms) -> Optional[str]

def parse_upload_section(configuration) -> Tuple[Optional[UploadConfig], Optional[str]]
def is_thing_name(value) -> bool
def object_keys(prefix, thing_name, workflow_id, record) -> Tuple[str, str]
def describe_upload(config, clip, now_ms) -> dict
def failure_reason(error) -> str
def redacted(text, limit) -> str
def transfer_bandwidth(max_bytes_per_second) -> Optional[int]

class ClipUploader:
    def __init__(self, config, thing_name, store=None, s3_factory=None, transfer_config_factory=None,
                 clock=time.time, gate=None, scan_interval_s=SCAN_INTERVAL_S,
                 attempt_waits_s=ATTEMPT_WAITS_S, retry_interval_s=RETRY_INTERVAL_S,
                 summary_interval_s=SUMMARY_INTERVAL_S, wait=None)
    def start(self) -> None
    def stop(self, timeout=None) -> None
    def is_alive(self) -> bool
    def step(self) -> bool
    def counts(self) -> dict
    def log_summary(self) -> None

class ClipUploadReconciler:
    def __init__(self, store=None, s3_factory=None, transfer_config_factory=None, thing_name=None,
                 clock=time.time, uploader_factory=None)
    def on_configuration(self, configuration) -> None
    def describe(self, clips, now_ms=None) -> Optional[List[dict]]
    def stop(self, timeout=None) -> None
```

**Configuration**, the `upload` object of the same `workflowClips` section:

| Key | Required | Type and limits | Default |
|---|---|---|---|
| `enabled` | yes | `true` or `false`, also as the strings `"true"` and `"false"` | off |
| `bucket` | yes | a bucket name: 3 to 63 lower-case letters, digits, dots and hyphens | none |
| `prefix` | yes | a string of at most 256 bytes that ends in `/`, does not begin with `/`, and has no `//` and no control character. For the Portal's layout: `dda-telemetry/clips/<usecase id>/` | none |
| `bucketOwner` | no | a string of twelve digits | none; for a bucket named `dda-inference-results-<account id>`, the account in the name |
| `kinds` | no | a list of 1 to 16 kind labels | every kind |
| `requireFaceBlur` | no | boolean, also as the strings | `false` |
| `maxAgeHours` | no | whole number, 1 to 720 | 24 |
| `maxClipBytes` | no | whole number, 1,048,576 to 2,147,483,648 | 268,435,456 |
| `maxBytesPerSecond` | no | whole number of at least 65,536 | no limit |

A whole number is accepted as an `int`, a `float` with a whole value or a string of digits, as the bound is (4.3).

`parse_upload_section` returns the configuration, or `None` with what is wrong.

- **Off without a word:** the section is absent, or `enabled` is `false`. That is the state of every device that has not turned the upload on.
- **Off with one WARNING** per distinct problem, which names the key: the section is not an object, `enabled` is anything but a boolean, a required key is missing, a value is outside its limits, `bucketOwner` contradicts the account in the bucket's name, or **the section holds a key this table does not name.** `ExportConfig` ignores unknown keys. Here they switch the upload off, because the section holds privacy controls: a `requireFaceBlur` that is misspelt must not upload the clips it was meant to keep on the device.
- `UploadConfig.from_component_configuration` is the first half of that pair, as `ExportConfig` has it (`sample_export.py:211-244`).

**The reconciler.** `ClipUploadReconciler.on_configuration` is the second listener of the poller, which calls it after every good read, so every 5 s. It parses the section and compares the result with the configuration in force. When they differ, it tells the uploader of the old configuration to stop, without waiting for it, because this is the poller's thread, and starts one for the new configuration. With no configuration there is no uploader, no thread and no client. A configuration is not in force either while the device's thing name (`AWS_IOT_THING_NAME`) is absent or is not one key segment (`[A-Za-z0-9:_-]{1,128}`).

**The worker** is one daemon thread, `clip-uploader`, per configuration. It holds a lock of the reconciler while it runs, so the worker of a new configuration sends its first object only when the one before has ended. Its loop is `step`, and a wait of 30 s when `step` found nothing:

1. Read every clip folder through `store.view`. A clip whose upload state says `uploaded` or `failed` has its outcome. Of the others, the ones Requirement 16.4 selects are due, unless their state says `pending` and is younger than 15 minutes. A selected clip larger than `maxClipBytes` gets the state `skipped`, `too_large`, once. A clip whose state says `pending` and that is no longer selected gets `failed` with the reason it had, and one ERROR.
2. Take the newest clip that is due, over all folders, by `(startTs, clipId)`. Open its media with `store.open_media` and compute the SHA-256 of that descriptor. If it differs from the record's, the state is `failed`, `sha256_mismatch`, and nothing is sent.
3. Send the media with `upload_fileobj` to `<prefix><thing name>/<workflow id>/<yyyy-mm-dd>/<clip id>.mp4`, with `ContentType`, the hash as the metadata `sha256`, and `ExpectedBucketOwner` when the owner is known. Then `put_object` the record at the same key ending in `.json`: the validated record with `deviceId` and `uploadedAt`. The media goes first, so a reader of the bucket never finds a record without its media.
4. Write the upload state through `store.write_upload_state`: `uploaded` with the time, or `pending` with the reason and the number of tries so far. With `maxBytesPerSecond`, wait until the clip's bytes are within the limit (below). Then look again, so a clip that was published meanwhile goes before older ones.

**Tries** (Requirement 17.2). Each object is tried three times. The worker waits 5 s after the first failure and 30 s after the second. After the third it writes `pending` and waits 120 s before it takes another clip. A `pending` clip is due again 15 minutes after its state was written (`updatedAt`), which also holds across a restart of LocalServer.

**The transfer** (Requirements 17.1, 17.4, 17.6). The managed transfer gets a `TransferConfig` with parts of 8 MiB, `use_threads=False` and, where the image's `boto3` knows more than one transfer client, the classic one.

- Without threads it reads a part only when it sends it. With threads the library may hold ten parts of a file object at once (its setting `max_in_memory_upload_chunks`), which would be 80 MiB. That figure is the library's default and was not measured. Measured without threads, with the S3 client of three backend images: an upload of 96 MiB held 10.6 to 10.7 MiB (section 16).
- `max_bandwidth` is nine tenths of `maxBytesPerSecond`, the figure the worker's own wait counts with too (the bandwidth limit, below).
- The media is read through `_MediaReader`, which reads the descriptor that `open_media` checked and refuses to read once the worker is told to stop. An upload in flight therefore ends at its next part, the transfer aborts the upload in parts, and no state is written.
- The default client is `boto3.client("s3")` with a connect timeout of 10 s and a read timeout of 60 s. It takes the credentials the container gets from the device's token exchange: the factory passes none.
- The client repeats a request once by itself (`retries` with `max_attempts` 1) when the connection or the service fails in a way the client takes to be passing. A part that fails once is then sent again, and the object does not lose one of its three tries for it. The client's default of several repeats is not used: the uploader has its own tries and rounds. When the owner is known, a handler on the client's `provide-client-params.s3` event adds `ExpectedBucketOwner` to every request. The transfer's own abort of an upload in parts does not pass the caller's extra arguments, so without the handler that one request would not carry the owner.

**The bandwidth limit** (Requirement 17.4). The worker holds the limit from one clip to the next, and the transfer spreads the bytes of a clip. Both count with nine tenths of `maxBytesPerSecond`, which is `transfer_bandwidth`.

- **Between clips.** When a clip's upload state is written, `_keep_within_limit` waits until the bytes the clip handed to S3, divided by the time since its media first began to be sent, are within that figure. The bytes are the media's size once for every try of the media, and the record's size once for every try of the record. The state is written first, so the list shows the outcome without the wait. A stop ends the wait at once. The wait is never longer than the bytes need, whatever the clock did meanwhile.
- **From when.** `_MediaReader.began`. The S3 client can read the media from its start more than once before it sends it: for an address that is not HTTPS it reads it twice to hash it. The pass that sends is the last, so `began` follows every read from the start in the first try that reads the media, and stands from the next try on. Measured, that read comes 0.1 to 1.1 ms before the first byte of the body arrives (section 16). A request that S3 refuses before the client reads the media hands nothing over: while no try has read the media, there is no wait.
- **Within a clip.** The transfer's limiter (`s3transfer`) is asked each time the client has read a piece of the media. It lets the first piece of an object go without a wait, spaces the others, and is made anew for every object. A piece is what the client reads at once: 1 MiB over HTTPS, where it sends the body in `aws-chunked` pieces with a checksum trailer, and 256 KiB over HTTP. A last piece of less than 256 KiB goes with the one before it. So an object of less than 1.25 MiB leaves in one go, and the limiter by itself holds nothing for it. With the transfer alone, as in revision 3, a backlog of files of 1 MiB went at 96 times a limit of 1 MiB/s over HTTPS, and files of 2 MiB at 1.78 times (section 16).
- **What the limit is, then.** The average from the first byte of one clip to the first byte of the next. It does not smooth the traffic: each piece leaves at the speed of the line, and the last piece of one clip can be followed by the first of the next. Measured over HTTPS, the bytes of any period were at most 1,161 KiB more than the limit times the period.
- **Nine tenths.** The rest is for what the worker cannot time or count. The first part of a clip that goes in parts is read before its request is made, 3.5 to 15.3 ms before its first byte arrived on the loopback address and longer on an uplink, so `began` is early by that much. With the whole limit the worker ran at 0.984 to 0.9999 of it, which leaves no room for that. And the client can repeat a request.
- **A request that the client repeats by itself,** once, as the transfer above lets it, is not a try, and its bytes are counted once. For an object of 256 KiB or more the transfer's limiter holds the repeat back, `began` follows it, and the clip stays within the limit: measured 0.67 to 0.98 of it for a file of 1 MiB. A smaller object can go twice at once: measured 1.45 to 1.77 times a limit of 65,536 B/s for a file of 200 KiB, which is 124 to 174 KiB more than the limit allows in that time.
- **The wait belongs to the worker.** The worker of a changed section, or of a restarted LocalServer, begins its first clip at once.

**What is recorded and shown** (Requirements 18.2, 19.3).

- The reason of a failed upload is `failure_reason(error)`: S3's error code with the operation, such as `AccessDenied (PutObject)`, taken from the error's `response` or from the text of an error that wraps it, and else the class of the error. It is at most 200 characters and has passed `redacted`, which is `workflow_core.stream_url.redact` with the credential store's values. The error's message is never stored: it names the bucket and the key. It goes to the log, through `redacted` too, with one WARNING per try.
- `describe(clips)` is what the list route gets through `runtime.clip_uploads`: for each clip `{state, uploadedAt}` and `reason` when there is one. A clip with an upload state shows it. A clip without one shows `pending` when the configuration selects it, and `skipped` with `kind`, `face_blur`, `too_old` or `too_large` when it does not. Without that, a clip the section never uploads would show as pending for ever.
- A state that cannot be written, and a clip whose upload fails in a way the worker did not foresee, leave the clip alone for 15 minutes. The design of revision 2 had "the next scan uploads again", which would send a clip every 30 s while a state cannot be written.
- While it runs, the worker logs one INFO line every 10 minutes with the clips uploaded, failed and skipped since the line before, the bytes sent, and the clips pending.

**What Part B adds to Part A's files:** the upload state in `store.py` (4.1), one line of `retention.py` that counts it, `upload` in `clip_to_dict` and `_clip_uploads` in `api.py` (4.4), `_start_clip_upload` and `clip_uploads` in `runtime.py` (4.5), and the Cloud column in the panel (5.3).

**What it needs outside the device,** which this specification does not change: the Device_Role may put objects under the prefix, which the dashboards design records as granted on the default results bucket (section 12.5 there), and may abort an upload in parts there; the bucket expires objects under `dda-telemetry/clips/` (section 12.4 there) and aborts incomplete multipart uploads. `docs/workflow-clips.md` names these for whoever turns the upload on, and says that an upload puts footage of people into the cloud, with the controls.

## 7. Error handling

| Operation | Failure | Recoverable | The caller receives | Log |
|---|---|---|---|---|
| Engine start: create the Clip_Root | the path is a file or a link, the file system is read-only | yes: every retention pass tries again | list: 200 and empty; media: 404 | ERROR once per start |
| Engine start: owner and mode of the new Clip_Root | the user or the group is not there, no permission | yes: the component's start script sets both at its next start | list and media work; a publisher of the group cannot write yet | WARNING with the traceback |
| Engine start: start the retention thread | any exception | no, until LocalServer restarts | list and media work; the folder is not bounded | ERROR with the traceback |
| List: registration lookup | unknown id | no | 404, the engine routes' message | none |
| List: `limit` | not a whole number | no | 400 from the application's validation handler | ERROR by that handler, as for every route |
| List: open the folder | absent | no | 200, empty | none |
| List: open the folder | a link, not a directory, no permission, an I/O error | on the next request | 200, empty | WARNING, at most once a minute per folder |
| List: reading the folder, or the bound and the usage | any other exception | on the next request | 200 and empty; `storage: null` | ERROR with the traceback |
| List: one record | too large, not JSON, a rule of R2 broken, a link | when the producer publishes it again | the clip is absent; `skipped` counts it | WARNING once per version of the file, with the file and the reason code |
| List: the media of a record | missing, not regular, a second link, another size | as above | as above | as above |
| Media: credential | missing or invalid while sign-in is on | the client signs in | 401 | INFO by the sign-in module, as today |
| Media: lookup | unknown registration, a bad clip id, not published | no | 404 "Clip not found" | none |
| Media: reading the folder | any exception of the store | on the next request | 404 "Clip not found" | ERROR with the traceback |
| Media: range | unsatisfiable | the client asks again | 416 with `Content-Range: bytes */size` | none |
| Media: stream slots | 16 in use | yes, after `Retry-After` | 503 | WARNING, at most once a minute |
| Media: read while sending | an I/O error, or the file shrank | no | the connection closes before `Content-Length` is met; the player shows its error message | WARNING with the workflow id, the clip id and the offset |
| Media: the client disconnects | not a failure | n/a | nothing | none |
| Retention: the setting | not a whole number, out of range | the default applies | nothing | WARNING once per distinct value |
| Retention: one removal | no permission, read-only, busy | the next pass tries again | nothing | one ERROR per pass with the count and the first error |
| Retention: anything else in a pass | any exception | the next pass | nothing | ERROR with the traceback |
| UI: the list request | network error, 401, 404 from an older backend | the next poll | the section keeps its last list, or stays hidden | console |
| UI: the `video` element | 404, 401, 503, a format the browser cannot decode | the user chooses the clip again or downloads it | the alert of 5.3 in place of the element | none |
| Engine start: set up the clip uploader | the module cannot be imported, the listener cannot be added | no, until LocalServer restarts | list and media work, the folder is bounded; no clip is uploaded | ERROR with the traceback |
| Part B: configuration | incomplete, not valid, or with a key the section does not know; no thing name | when it is corrected | nothing is uploaded; the entries of the list carry no `upload` | WARNING once per distinct problem, naming the key |
| Part B: the list asks for the upload states | any exception of the uploader | on the next request | the list as without an uploader: no `upload` in its entries | ERROR with the traceback |
| Part B: hash | differs from the record | no | upload state `failed`, `sha256_mismatch` | WARNING |
| Part B: size | larger than `maxClipBytes` | when the setting allows the size | upload state `skipped`, `too_large` | none |
| Part B: S3 | denied, throttled, network, the bucket of another owner, no client | 3 tries, then every 15 minutes while the configuration selects the clip | upload state `pending` with S3's code or the error's class, then `failed` with the same reason | WARNING per try with the redacted message, ERROR when given up |
| Part B: the clip is removed before or while it is sent | not a failure | n/a | no upload state; the object may already be in the bucket | none |
| Part B: write the upload state | any `OSError` | the clip is looked at again after 15 minutes | nothing | WARNING |
| Part B: anything else in the upload of one clip | any exception | the clip is looked at again after 15 minutes; the other clips go on | nothing | ERROR with the traceback |
| Part B: anything else in a pass | any exception | the next pass, 30 s later | nothing | ERROR with the traceback |
| Part B: switched off or replaced while an object is in flight | not a failure | n/a | the upload ends at its next part and is aborted; no upload state | INFO "Clip upload is off" |

No failure in this table reaches a workflow run, and none stops LocalServer.

## 8. Validation of external inputs

| Input | Required | Type and limits | On failure |
|---|---|---|---|
| `registration_id` (path) | yes | any string; used only as the key of a database lookup | 404 |
| `clip_id` (path) | yes | `[A-Za-z0-9][A-Za-z0-9_-]{0,127}` in full | 404 |
| `limit` (query, list) | no | whole number; clamped to 1 to 2,000; default 2,000 | 400 when it is not a whole number |
| `download` (query, media) | no | boolean; default false | 400 when it is not a boolean |
| `token` (query, media) | while sign-in is on | checked by `authorize_credential` | 401 |
| `Range` (header) | no | one of the three forms of 4.2, numbers of at most 18 digits | ignored, or 416 |
| `If-Range` (header) | no | compared as a string with the entity tag | the range is ignored |
| Clip folder name | n/a | the workflow id of a database row: not empty, not `.` or `..`, at most 255 bytes, no `/`, no NUL | no folder |
| File names in a folder | n/a | `<clip id>.mp4`, `<clip id>.json`, and `<clip id>.upload.json` beside a published clip | a stray |
| File types in a folder | n/a | regular, one link, never through a link | absent for the routes, a stray for the pass |
| Clip record | n/a | at most 8,192 bytes, UTF-8, a JSON object, the fields of Requirement 2.1 | not listed, counted in `skipped` |
| Media file | n/a | its size equals the record's `file.bytes` | not listed, not served |
| `workflowClips.retentionBytes` | no | whole number, 67,108,864 to 1,099,511,627,776 | the default, 8,589,934,592 |
| Upload state file | n/a | a regular file with one link of at most 1,024 bytes, UTF-8, a JSON object with the fields of 4.1, each typed and bounded | not a state: the clip has none; a file that is not regular, has a second link or is larger is a stray |
| `workflowClips.upload` (Part B) | no | the table of section 6; no key it does not name | the uploader stays off, with a WARNING that names the key |
| The device's thing name (Part B) | while the upload is on | `[A-Za-z0-9:_-]{1,128}`, from `AWS_IOT_THING_NAME` | the uploader stays off, with a WARNING |
| An error of the S3 client (Part B) | n/a | its `response["Error"]["Code"]` and operation, or else its class; at most 200 characters after redaction | the class of the error |

The content of a media file is not validated. It is served as `video/mp4` with `nosniff`, and a browser that cannot decode it shows the player's error message.

## 9. Invariants and who enforces them

| Invariant | Owner, and why there |
|---|---|
| The clip routes open only regular, single-link files inside the registration's clip folder, and never through a link | `ClipStore`: every open goes through the three descriptor steps of 4.1. One place, so that no route can build a path by itself. |
| The workflow id that becomes a path component comes from the database | The two route functions: they pass `registration.workflow_id`, and `ClipStore` has no function that takes a registration id. |
| What is listed is what is served | `ClipStore`: `view` and `open_media` use the same record validation and the same media checks. |
| A clip is published at one instant | The publishing contract (the record's rename is last) and `view`, which lists only from records. |
| No value of a record becomes a path, a header or markup | `parse_record` reduces a record to typed, bounded fields; `media_response` builds the file name from the clip id; the panel renders strings as text. |
| The media route never sends a type a browser would execute | `media_response`: the fixed content type and `nosniff`. It matters because cookies are shared between the ports of one host. |
| A range answer has exactly the bytes its header names | `parse_range` and `_ClipStream`, with `Content-Length` computed from the same pair. |
| Every descriptor and every stream slot is given back | `_ClipStream` and its `_Lease`: the `finally` of `__call__` and the finalizer, both through one release that runs once. |
| At most 16 clip answers are being sent | The slot counter in `media.py`, under a lock. |
| An answer in flight holds no database connection | The media route: it closes the session before it builds the answer, because the newer framework generation would keep it open until the answer has been sent. |
| The folder is within the bound after each pass, apart from strays younger than 900 s | `ClipRetention.sweep_once`: it counts every file, not only clips. |
| No setting can switch the bound off | `retention_bytes_from`: anything invalid is the default. |
| Clip code never runs in a workflow run and never stops LocalServer | The design has no hook in the executor; `runtime.py` contains the start block; the retention loop catches everything. |
| The page of a workflow without clips is as it is today | `ClipsPanel` renders nothing without data and mounts `ClipsSection` only with data. |
| One stream per page | `ClipsSection`: one selected clip, one `video` element, keyed by the clip id. |
| The token goes only where the image routes already send it, a `token` query parameter of a media address | `registrationClipMediaUrl`, called only for the `video` source and the download links. |
| Part A does not depend on Part B | No import of `uploader.py` in `store.py`, `media.py`, `retention.py` or the routes. The engine's start imports it inside a contained step, and the list route asks the runtime for the upload states and takes "none" for any failure. Tests assert each. |
| Off means nothing | `parse_upload_section` and `ClipUploadReconciler`: without a configuration there is no uploader object, so no thread, no client, no request and no file. `boto3` is imported inside the two default factories only. |
| A setting that is not understood never uploads more than a valid one | `parse_upload_section`: anything that is not valid, also an unknown key, gives no configuration. |
| Every object key lies under `<prefix><thing name>/` | `object_keys`: the configured prefix, the validated thing name, the folder's name (one path component) and the validated clip id. No value of a record but `startTs`, as a date, reaches a key. |
| From one clip to the next, the upload stays within `maxBytesPerSecond` | `ClipUploader._keep_within_limit`: the one place that knows what a clip handed over in all its tries, and from when. The transfer's `max_bandwidth` spreads the bytes of one object and holds no limit between objects. |
| What is uploaded is the file the record describes | The worker hashes the descriptor that `open_media` opened and checked, and sends from the same descriptor. |
| One object at a time, also across a change of the configuration | One worker thread per configuration, and the reconciler's lock that a worker holds while it runs. |
| Neither the list nor an upload state names the bucket or a key | `failure_reason` stores S3's code and the operation, or the error's class, never its message; `describe_upload` returns `state`, `reason` and `uploadedAt` only. |
| LocalServer writes one kind of file under the clip root | `ClipStore.write_upload_state`: only a document `parse_upload_state` accepts, only beside a record that is there, through the folder's descriptor, never through a link. |

## 10. Edge cases

- **A clip is removed while it plays.** The answer in flight completes. The browser's next range request gets 404, the `video` element reports an error, and the player says that the clip was removed.
- **The record is renamed before the media,** against the contract. The clip is skipped as `media_missing` until the media arrives, and is listed from then on.
- **The producer stops between the two renames.** The media file is a stray and is removed after 900 s.
- **A finished session is published afterwards by a tool that moves old files in.** Their modification times are old, their inode change times are new, so no pass takes them for abandoned files. Their `startTs` is old, so they are the first to go when the folder is over its bound.
- **Two producers use one clip id.** The later rename wins. While record and media do not match, the clip is skipped.
- **A clip is replaced under the same id while it plays,** against the contract. The answer in flight reads the old file to its end. A later request gets the new file with a new entity tag.
- **The registration is invalid, removed or superseded.** Both routes work for any registration row. Two versions of a workflow show the same clips, and the Version column says which made each.
- **The workflow is no longer on the device.** Its clips stay until the bound removes them. No page shows them.
- **The Clip_Root is a link or a file.** The feature is inert, with one ERROR per start.
- **The Clip_Root is deleted while LocalServer runs.** The next pass creates it again.
- **The component restarts.** The start script sets owner and mode on everything in the folder. That changes inode change times, so a stray lives up to 900 s longer.
- **The disk is full.** A pass still works, because removing needs no space.
- **The configuration cannot be read in the first 60 s after a start.** The first pass then runs with the default bound, and later passes use the configured one as soon as it is read.
- **`startTs` lies far in the future.** The clip sorts first and is the last to be removed. Nothing else follows from it.
- **Sixteen players are held open.** A player that is paused keeps its answer, and with it one of the 16 stream slots, until the browser closes the connection. The seventeenth request gets 503 with `Retry-After`, and that player shows its message. The list route and every other route answer as before, because an answer holds no database connection.
- **The local login is on and the token sign-in is off.** The media address carries the token of the local login's stored session.
- **The token expires during a long clip.** The next range request gets 401 and the player shows its message. Choosing the clip again uses the session's current token.
- **A row is chosen while the player's place is outside the window.** The page moves by the least amount that brings the whole picture into view. A window lower than the picture and its margins shows the picture's nearer edge.
- **The browser cannot decode the clip,** for example H.265 or a 10-bit format. The player shows its message and the download link.
- **The download link in WebKit.** In the Linux WebKit build of the test, the link opened the clip instead of saving it. Safari was not tested.
- **A method other than `GET`.** 405.
- **The upload is switched off, or its section changes, while a clip is being sent.** The worker stops reading the file, so the upload ends at its next part of 8 MiB and is aborted. The clip keeps no upload state and is taken again when a configuration selects it.
- **The upload is switched off, or its section changes, during the wait between two clips.** The wait ends at once, and the worker with it. The clip before has its upload state already. The worker of the changed section begins its first clip without that wait.
- **The S3 client repeats a request by itself.** The request's bytes go twice and are counted once. For 256 KiB or more the transfer's limiter holds the repeat back and the clip stays within the limit. A smaller request can go twice at once (section 6).
- **A clip is removed while it is uploaded.** The upload ends with the clip's bytes. No upload state is written, because the record is gone, and the object stays in the bucket until the bucket's rule removes it.
- **The upload state cannot be written,** for example on a file system that became read-only. The clip is left alone for 15 minutes and is then uploaded again, to the same key.
- **A publisher writes an upload state itself.** It is read as input: typed and bounded, never part of a path or a key. A state that says `uploaded` keeps the clip from being uploaded, which a publisher could also do by not publishing the clip.
- **A clip is not selected today and is selected tomorrow,** because `kinds`, `requireFaceBlur` or `maxClipBytes` changed. It has no outcome, so it is uploaded. A clip that was uploaded is not uploaded again, also to another bucket.
- **The bucket belongs to another account than the one expected.** S3 refuses every request. The clips stay `pending` with `AccessDenied` and become `failed` when they are older than `maxAgeHours`.
- **The uplink is down for a day.** Each clip is tried three times every 15 minutes at most, one clip after another with 155 s of waits per round, so the device sends a few requests a minute. Clips older than `maxAgeHours` become `failed`.
- **The device has no thing name,** for example a backend that was started outside Greengrass. The upload stays off, with one WARNING.
- **A UI and a backend of different versions.** Both images ship in one component version. If the list route answers 404, the section stays hidden.

## 11. Correctness properties

### Property 1: The list equals the folder

For any content of a clip folder, `view().clips` holds exactly the clip ids whose record passes `parse_record` and whose media is a regular file with one link and the record's size, ordered by `(startTs, clipId)` descending, and `skipped` counts the other records.

**Validates: Requirements 2.3, 2.4, 3.1, 3.5**

### Property 2: Range arithmetic

For any size of at least 1 and any header string, `parse_range` returns `None`, `UNSATISFIABLE` or a pair with `0 ≤ first ≤ last < size`. For any way of cutting `0..size-1` into consecutive ranges, the bodies of the answers joined equal the file.

**Validates: Requirements 4.2, 4.3, 4.4**

### Property 3: Containment

For any registration id and clip id strings, every file the routes open is a regular file with one link directly inside the registration's clip folder, or no file is opened and the answer is 404.

**Validates: Requirements 5.1 to 5.4**

### Property 4: Record validation is total

For any bytes, `parse_record` returns a record or a reason and never raises, and a returned record has only the fields of Requirement 2.1, each within its limits.

**Validates: Requirements 2.1 to 2.3, 5.5**

### Property 5: The bound

For any folder content and any limit in range, after `sweep_once` the bytes under the root are at most the limit, or every remaining file is a stray younger than the grace period. The clips removed for the bound are the oldest by `(startTs, clipId)`: no kept clip is older than a removed one.

**Validates: Requirements 7.1, 7.5, 7.6, 7.7**

### Property 6: Nothing leaks

For any sequence of answers that complete, are abandoned by the client or are never started, the number of open descriptors and of taken stream slots returns to its value before the sequence.

**Validates: Requirements 4.9, 4.10**

### Property 7: Isolation

With a failure injected into the store, the retention or the uploader, the list route answers 200 with an empty list or 404, the media route answers 404, and the engine's start returns as before.

**Validates: Requirements 1.2, 7.9, 11.3**

### Property 8: Upload keys stay under the device's prefix

For any workflow id that can name a clip folder, any clip id and any start time, the two object keys are the configured prefix, the thing name, the workflow id, a date and the clip id, in that order, and nothing else.

**Validates: Requirements 16.1, 19.2**

## 12. Testing strategy

**Baselines that stay green:** the backend suite under `test/backend-test/workflow_engine` with `PYTHONPATH=src/backend:test/backend-test`, the two guard suites `.kiro/steering/builds.md` names, `test/backend-test/test_py310_compat.py`, and the device web UI's `npm test` and `npm run build`.

**Backend unit tests,** new files under `test/backend-test/workflow_engine/`. All run on a development host, with temporary directories and no device.

| File | Covers |
|---|---|
| `test_clip_record.py` | `parse_record`: one case per field rule and reason code; a hypothesis test of Property 4 |
| `test_clip_store.py` | `view`: order, `skipped`, strays; the publish sequence step by step; the cache, by counting reads; a linked folder, a linked record, a linked media file, a hard-linked media file, a FIFO and a directory named like a clip; `open_media`; removal; `parse_upload_state`; the upload state as a part of its clip, as a stray when it is a link, a directory or too large, read once per version; `write_upload_state`: what it writes, the rename, a clip that is gone, a link in its way, every open inside the folder; Property 1 with upload states beside the clips |
| `test_clip_media.py` | `parse_range` by table and by hypothesis (Property 2); `media_response` through the test client: 200, 206, 416, `If-Range`, `download`, the headers; a whole read with the record's SHA-256; parts joined; an abandoned read closes the file; the 17th stream gets 503; a response that is never called is cleaned up |
| `test_clip_routes.py` | The list route in an application with the engine's router, as `test_workflow_engine_api.py`; the media route lifted from `download_file.py` with `ast`, as `test_overlay_image_serving.py`, against the real `authorize_credential`: open access, sign-in on without a token, with a valid token; requests for another workflow's clip, `..`, encoded separators and NUL, with a recording of every `os.open` (Property 3); answers that are returned and not yet sent hold no database connection |
| `test_clip_retention.py` | The setting, value by value; that the first pass waits for the configuration and for at most 60 s; the bound's order; the ceiling; strays by content time and by inode change time; a clip removed while a descriptor is open; a failing removal; an upload state counts with its clip and goes with it; Property 5 by hypothesis, with upload states; `usage` |
| `test_clip_engine_wiring.py` | `_start_clip_folder` with a fake poller and a temporary root; `clip_storage` without a retention; `_start_clip_upload`: the second listener, nothing started until a read switches the upload on, no reconciler without a poller, a set-up that fails is contained; a store, a retention or an uploader that raises (Property 7); that the store, the media response, the housekeeping and the routes import no uploader, that the start imports it only in its own step, and that the uploader imports the cloud client only in its two factories |
| `test_clip_uploader.py` | `parse_upload_section`: what is off without a word, each problem by key, an unknown key, the number forms, the owner; the selection; the keys, with Property 8; the worker with a stand-in for S3 and a clock of its own: media then record, the uploaded record, newest first also for a clip published meanwhile, one object at a time, parts of at most 8 MiB, no descriptor left open; what is not uploaded; the wait between clips under a limit: its length with the record and every try in it, the time an upload took, the pass that sends, a backlog of several sizes, a clip that stays `pending`, what was never read, a stop during it, a clock that was set back, and none without a limit; three tries with their waits, the later rounds, the clip that stays `failed`; the reasons; the two default factories against modules that stand in for `boto3`: no credential, the owner on every request, the transfer's settings; stopping; the summary; `describe_upload`; the reconciler with real threads: off, on, the same section again, a change, switched off, problems reported once, no thing name, one worker at a time; and, in a process of its own, that nothing is started, written or imported while the section is absent, off or not valid |

**Both framework generations.** The seven files are run twice: in an image with `fastapi==0.109.2`, and in the JetPack 6 image with FastAPI 0.162. The second run also proves the code on Python 3.10.

**In the repository's checks,** since revision 6. The seven files run at every pull request and at every push to `main`, in the job "Run the suites that need no image" of `.github/workflows/build-gate-suites.yml`, as its step "Workflow clip suites": under Python 3.11, in the job's virtual environment, without an image and with `--noconftest`, as the job's other steps run, apart from one that `main` added on 2026-12-19, "dda_triton suites", which loads the conftest files. The packages of that environment come from the two lists in `.github/build-gate-suites/`, one exact version each. The nine backend packages that the files and the backend modules they import need have their pins of `src/backend/requirements.txt` there. One of them is SQLAlchemy, which the list `requirements-test-venv.txt` has since revision 7, for this step. The step selects the files by the name pattern `test_clip_*.py`, so a new file of that name runs there too and must pass without an image. No workflow of the repository runs the device web UI's tests, so no check runs the three frontend test files below.

**Frontend unit tests,** jest.

| File | Covers |
|---|---|
| `clips.test.ts` | Every helper of 5.2, the three faces marks, lengths and sizes at their edges, the four upload states and their reasons, the names of the four kinds, a kind without a name, and the order of the kinds by their names |
| `details/ClipsPanel.test.tsx` | Nothing rendered without data and with an empty list; each column; the name of each kind in the column, in the filter's choices and in the player, and a clip of a kind without a name; the counter and the description with and without `usedBytes`; the kind and faces filters and the text filter; ten rows a page; a selection renders one `video` with the expected address, without the `autoplay` attribute, started by `play()` on `loadedmetadata`: without a token, with the token of the token sign-in, with the local login's; the picture is brought into view when a clip is chosen and not on a refresh, and its box has the record's shape; another selection replaces it; Close removes it; the download links carry `download=true`; `onError` shows each of the two messages in place of the element, and choosing again loads again; the empty state while a clip is open; the poll interval; the Cloud column: absent without `upload`, each state with its reason, its place, its sentence, in the player's details, a reason rendered as text |
| `details/DeployedWorkflowDetails.clips.test.tsx` | The section sits between the continuous panel and the Executions table when the list has clips, and is absent when it has none |

The five existing test files of the page are not changed. jsdom does not play media, so the test of the start replaces `play` with a mock.

**Integration, on this machine, scripts in the task folder.**

- **Protocol over HTTP.** The two routes as they are shipped, in a stand-in application with the device API's middleware and exception handlers, under both framework generations, over a clip folder with first-stage clips: the list against the folder, whole reads against the records' hashes, the range forms, the requests for what is not a clip, abandoned reads, and the seventeenth answer with the list route beside it. Each run is made twice: with the upload section absent, and with the uploader on against a stand-in for the cloud, where the list carries each clip's `upload` and names no bucket and no key.
- **The uploader with the S3 client of the backend images.** The shipped uploader, with its own client factory and transfer settings, inside a backend image without a network, against a stand-in for S3 on the loopback address, over HTTPS as a device speaks to S3 and over HTTP: first-stage clips arrive with the SHA-256 of their records, in parts of at most 8 MiB, each request with the expected owner, one object at a time; the memory an upload of 96 MiB holds; the bandwidth limit from each clip to the next, for first-stage clips and for backlogs of files of 200 KiB to 2 MiB under 1 MiB/s and under 65,536 B/s; the pieces in which the client sends an object; a request that the client repeats by itself; the worker switched off during its wait between two clips; the upload switched off in flight; failures as the client reports them; and the rate of a thread that stands in for the engine's Python work while the uploader sends.
- **Scripted browser.** The built UI and the backend routes, started against a stand-in for the rest of the device API and a clip folder with first-stage clips. A script opens the workflow's page, chooses a clip in the section, and asserts Requirement 13.4 in Chromium, Firefox and WebKit. It judges the answers to the media requests by the device API's own count, keeps screenshots, and measures how the table lies in windows of 1280, 1440 and 1920 px. With the uploader on in the stand-in, it reads the Cloud column. A recording of one run in Chromium is made for the owner. Two further scripts came with revision 5:
  - One reads the Kind column of every row against the kind of the row's record. It runs over the check's clip folder with a clip of a kind without a name added, over the records of the clips that a device listed, and over the records that the first producer's publisher writes for its clips.
  - The other opens the page in windows of 1280, 1440 and 1920 px, with nine and with ten columns. At 1280 px it clicks the Download link of every row of the first page, without scrolling sideways. Two side measures with nine columns go with it: one opens the page in windows of 1024, 768, 480 and 320 px, and one makes the window of an open page narrower, from 1440 to 1280 px, and times how soon the Actions column is sticky.
- **Publisher rehearsal.** The producer publishes, the list is read, and every listed clip read over HTTP has the bytes the producer wrote.
- **Cost.** The stand-in load test of section 16, as a guard against a regression, not as a unit test, because a timing test fails by chance on a busy machine. It is run with the upload section absent, and with the uploader configured and at rest.

**Only on a device, after the owner's go-ahead,** and reported as pending until then:

- The component built from the branch starts healthy, creates the Clip_Root with the expected owner and mode, and keeps what ran before working.
- The checks above against the device: the list equals what was published, every clip read over HTTP has its record's hash, the browser check from another machine.
- Requirement 11.5: the run rate of the continuous workflow with ten whole reads of a 30 MB clip.
- The bound over a soak, with `workflowClips.retentionBytes` merged to a low value for its length. This also shows in which form the nucleus hands the number to the listener.
- The token path on a device with sign-in on. The lab's device has open access, so this is checked there only if the owner turns sign-in on for the check.
- The upload from a device to a bucket: the section switched on by a configuration revision for a bounded test, the objects read back with their hashes, the section reset. This also shows the device's credentials, the role's grant and the bucket's region, which no test on a development machine can.
- Any variant other than JetPack 6 (Q4).

## 13. Build, compatibility and delivery boundary

- **One component, two images.** The backend and the device web UI are the two images of one LocalServer component version, so the change ships as one build per variant.
- **Pinned files.** The change touches none of the files of Requirement 12.2, so no baseline is updated and the build's guard suites need no change. They are still run before a build, as the build rules require.
- **No floor.** A workflow needs nothing from this change. A device without it has no section and no routes.
- **Order of work.** Code and tests are written and run on this machine. Because the Build Fleet builds from a pushed ref, commits on the feature branch come before the device check. The change is not proposed for `main` before a component built from the branch was checked on a device, which is the intent of `.kiro/steering/builds.md`. Each commit message says what was verified and where.
- **Nothing leaves this machine before the owner's go-ahead:** no push, no build, no change to a device.

## 14. Files

**New, backend:** `src/backend/workflow_engine/clips/__init__.py`, `store.py`, `media.py`, `retention.py`, `uploader.py`.

**Changed, backend:** `src/backend/workflow_engine/api.py` (one import, three constants, `clip_to_dict`, three contained reads, one route), `src/backend/endpoints/download_file.py` (three imports, one route), `src/backend/workflow_engine/runtime.py` (two module variables, `_start_clip_folder`, `_start_clip_upload`, `clip_storage`, `clip_uploads`, one block in `start_workflow_engine`).

**New, backend tests:** the seven files of section 12 under `test/backend-test/workflow_engine/`.

**New, frontend:** `src/frontend/src/components/deployed-workflow/clips.ts`, `clips.test.ts`, `details/ClipsPanel.tsx`, `details/ClipsPanel.test.tsx`, `details/DeployedWorkflowDetails.clips.test.tsx`.

**Changed, frontend:** `src/frontend/src/api/WorkflowRegistrationAPI.ts` (types and two functions), `src/frontend/src/components/deployed-workflow/details/DeployedWorkflowDetails.tsx` (one import, one element).

**Documentation:** `docs/workflow-clips.md` (new), `docs/user-guide/22-device-web-ui.md` (section 22.7).

**Changed at the pull request:** `edge-cv-portal/CHANGELOG.md` (one entry under "Unreleased"), `.github/workflows/build-gate-suites.yml` (the step "Workflow clip suites", the suite in the two lists of the file's header, and the count of the steps that run in the job's virtual environment), `.github/build-gate-suites/requirements-test-venv.txt` (SQLAlchemy and its dependency, and the step among those that the list names), `.github/build-gate-suites/requirements-test.txt` (the same count, in its header), `.github/dependabot.yml` (an entry for SQLAlchemy). Sections 22 and 23 have the reasons.

**Not changed:** `src/backend/app.py`, `src/docker-compose.yaml`, every Dockerfile, `src/backend/requirements.txt`, every recipe, `station_install/setup_station.sh`, `src/host_scripts/`, `src/frontend/package.json`, `hmi/`, `edge-cv-portal/` apart from the entry in its change log.

## 15. Open questions for the owner gate

They are the six of the requirements: Q1 whether Part B is built into this stage's LocalServer build; Q2 which first-stage clips are published on the lab's device; Q3 the state that device is left in; Q4 which other variants get a build and a device check before a pull request; Q5 who submits the build; Q6 when the build and the device change happen. The owner answered all six as proposed on 2026-12-12, so Part B is built. The go-ahead for the changes outside the development machine is asked for apart.

Decisions of this design that the owner may want different, none of which blocks the work: the folder `/aws_dda/clips`; writing by the group `dda_admin_group` and no upload route; the bound of 8 GiB for all workflows together, with no rule by age; the removal of anything in the folder that is not a clip after 15 minutes; clips listed per workflow and not per version; the section above the Executions table and hidden without clips; `Cache-Control: no-store` on clips; in Part B, `requireFaceBlur` off by default, uploads limited to clips of the last 24 hours, an unknown key of the section switching the upload off, and `maxBytesPerSecond` bounding the average from one clip to the next, at nine tenths of its value, without smoothing the traffic; and, in the Clips section, the four names of the kinds (Requirement 8.8), which the follow-up of revision 5 proposed. The owner has seen the four names and agreed to them, before the branch was pushed again on 2026-12-15.

## 16. Evidence (2026-12-12 to 2026-12-14)

Read-only checks of the lab's JetPack 6 device, and tests on a development machine with a prototype of `media.py`. Nothing was changed on the device.

| What | Result |
|---|---|
| Framework versions in the device's backend image, and in a JetPack 6 image built from this repository | Python 3.10.12, FastAPI 0.162.5, Starlette 1.7.0, uvicorn 0.23.2, pydantic 2.14.4, anyio 4.16.0; its `FileResponse` handles `Range` |
| Framework versions by `requirements.txt` | Python 3.11, FastAPI 0.109.2, Starlette 0.36.3, uvicorn 0.23.2 |
| The device's backend container | root, privileged, `/aws_dda` mounted read-write |
| Ownership on the device | `/aws_dda`: `dda_system_user:dda_system_group`, 775. Its subdirectories: `dda_admin_user:dda_admin_group`, 770. The default user is in `dda_admin_group`. `/aws_dda/clips` does not exist. 359 GB free. Sign-in is off. |
| The framework's `FileResponse` with `Range: bytes=100-199` | Starlette 0.36.3: 200, the whole file, no `Accept-Ranges`. Starlette 1.7.0: 206. |
| The prototype, 63 protocol checks per environment, behind the device API's middleware | 63 of 63 under both generations: whole reads with the record's SHA-256, five range forms, three unsatisfiable ranges, seven ranges joined, six ignored headers, `If-Range`, the download header, five requests for things that are not clips, 40 abandoned reads |
| A client that stops reading a 200 MB file after 0.25 MB | the backend read 9.4 MB and stopped; its memory grew by 0.5 MB |
| 40 clients that give up after 1 MB of a 200 MB file | the backend read 63 MB of a possible 8,389 MB; open files 9 before and 9 after |
| Browsers through the prototype route: Chromium 153, Firefox 155, WebKit 26.6; 14 first-stage clips that cover every combination of picture size, frame rate and kind | 72 of 72 cases: the record's duration and picture size, playback from the start, a seek to 75 % and back to 10 %, playback after the seek, no error |
| The same browsers through a route without byte ranges, 3 clips, both generations | Chromium 0 of 6: `seekable` ends at 0. Firefox 4 of 6: a seek past the downloaded part does not land. WebKit 0 of 6: error 2 after a seek. |
| The download link from another origin | With `Content-Disposition: attachment`: Chromium and Firefox save `<name>.mp4` with the record's hash; the WebKit build opens the clip. With the `download` attribute alone: no browser saves. |
| Cost, JetPack 6 image's versions, 256 KiB pieces, 30 MB clip, device API's middleware | Idle: `GET /health` p95 5.5 ms, largest event-loop delay 2.9 ms. One reader: 124 MB/s, p95 8.1 ms, delay 3.0 ms, engine stand-in at 96.5 %. Four: 173 MB/s, 17 ms, 29 ms, 95.1 %. Sixteen: 208 MB/s, 57 ms, 24 ms, 91.4 %. |
| The first stage's clips | 250 clips, 2.75 GB; H.264 High, yuv420p, no audio, the index at the front; 1920x1080 and 1280x720; 10 to 59.94 frames a second; 0.4 to 30.2 MB; 3.2 to 77.4 s; the producer's records 18 KB to 7.9 MB |

Found while building, with the built code on the same development machine:

| What | Result |
|---|---|
| The built routes with 16 answers held open, the database session left to the framework | FastAPI 0.109.2: the list route answers 200. FastAPI 0.162.5: the list route answers 500 after 30 s, `QueuePool limit of size 5 overflow 10 reached`. With the session closed before the answer starts (4.4): 200 under both. |
| Six ways of starting a clip through the built media route, elements made as React makes them: the `autoplay` attribute with `preload` as `metadata`, as `auto` and absent; `play()` on `loadedmetadata`, with and without the attribute; `play()` at once | Chromium 153 and Firefox 155 play and seek with all six. WebKit 26.6 (Linux build) plays and seeks only with `play()` on `loadedmetadata` and no `autoplay` attribute. With the other five it stops at 0.17 s and reports `stalled`. |
| Where the player opens when a row is chosen: Chromium, Firefox and WebKit, windows of 1440x900, 1280x720 and 1920x1080, a row chosen from the top of the page and one chosen from the table | Without help a part of the picture lies outside the window in all 18 cases, 131 to 361 px of its height. With the page moved and the box shaped from the record (5.3), the whole picture is inside the window in all 18. |
| Until revision 5, how far the table is wider than its place: Chromium, Firefox and WebKit, windows 1280, 1440 and 1920 px wide, the navigation open | Nine columns, a device without uploads: 137 to 144 px at 1280, where the Download links are outside the part that shows; 0 px at 1440 and at 1920. Ten columns, with Cloud: 249 to 258 px at 1280 and 89 to 98 px at 1440, the Actions column sticky and the Download links in view; 0 px at 1920. The page itself is never wider than the window, and no state word is broken. |

Part B, with the built uploader, in three backend images that the development machine holds, each without a network and against a stand-in for S3 on the loopback address. Every check ran over HTTPS, as a device speaks to S3, behind a certificate made for the check, and over HTTP:

| What | Result |
|---|---|
| The S3 client the images carry | JetPack 6: Python 3.10.12, boto3 1.44.19, s3transfer 0.19.3. JetPack 5: Python 3.11.9, boto3 1.43.40, s3transfer 0.19.0, with FastAPI 0.109.2. JetPack 7: Python 3.11.17, boto3 1.43.114, s3transfer 0.19.2. All three know the `preferred_transfer_client` setting and carry `awscrt`: 0.36.1 in the JetPack 6 and 7 images, 0.14.7 in the JetPack 5 image. |
| 51 first-stage clips, 332 MB, 7 of them larger than 8 MiB | Each object has the SHA-256 of its record, `video/mp4` and the hash as metadata. The larger ones went in parts of at most 8 MiB. Each record followed its media. Every request was signed and carried the expected owner. At most one request was in flight. The same in all three images and over both transports. |
| How the client sends the media, in the three images | Over HTTPS: in the HTTP chunked framing, `aws-chunked` with the trailer `x-amz-checksum-crc32`. It reads the media once, 1 MiB at a time, and a part of 8 MiB at once. Over HTTP: a plain body, and an object that goes as one request is read three times, twice to hash it before it is sent. |
| Memory held while 96 MiB of random bytes are uploaded, by `tracemalloc` | 10.6 to 10.7 MiB over HTTP and 11.2 MiB over HTTPS above the value before the upload, in each image. One part is 8 MiB. |
| The pieces of an object under a limit of 1 MiB/s: nine files of random bytes, 200 KiB to 10 MiB | Over HTTPS: pieces of 1 MiB, each arriving in one go, 1.11 s apart, the first without a wait. A file of 1,280 KiB less one byte arrived in one go, one of 1,280 KiB in two. Over HTTP: 384 KiB in one go, then pieces of 256 KiB, 0.28 s apart. The last read of the media from its start came 0.4 to 1.1 ms (HTTPS) and 0.1 ms (HTTP) before the first byte of the body arrived. For the file in parts, whose first part is read before its request is made: 3.5 to 5.5 ms and 13.5 to 15.3 ms. |
| The limit before the wait between clips: the head of revision 3 in the JetPack 6 image, backlogs of files of random bytes of 200 KiB, 430 KiB, 1 MiB and 2 MiB. From a clip to the next, as a multiple of the limit | Over HTTPS under 1 MiB/s: 28, 53, 96 and 1.78. Under 65,536 B/s: 458, 796, 1451 and 1.80. One object of 8 MiB under 4 MiB/s: 1.01. Over HTTP under 1 MiB/s: 32, 2.13, 1.18 and 1.02. Under 65,536 B/s: 506, 2.22, 1.20 and 1.03. |
| The same backlogs with the wait, in the three images, over both transports, in two checks | From a clip to the next at most 0.8999 of the limit in each of 96 backlogs. Over a backlog 0.875 to 0.900 of it. Every file arrived whole. |
| Two first-stage clips under 4 MiB/s, in the three images, over both transports | From its first byte until the next clip began: 3.47 to 3.60 MiB/s for a clip of 28.8 MiB in parts, 3.45 to 3.52 MiB/s for a clip of 8.0 MiB as one object. By itself, from its first byte to its last, the second ran at 4.05 to 4.06 MiB/s over HTTPS, because its first piece went without a wait. |
| In those backlogs and two files of 28.8 MiB and 8 MiB: the most that arrived in one go, and the most by which the bytes of any period exceeded the limit times the period | Over HTTPS: 1,024 KiB in one go, and 1,161 KiB over a period. Over HTTP: 430 KiB and 430 KiB. |
| The same cases with the whole limit for the transfer and for the wait, which is not shipped | From a clip to the next 0.984 to 0.9999 of the limit. |
| A request that the client repeats by itself: one `PutObject` of a backlog refused once with `InternalError`, after its body was read | A file of 1 MiB under 1 MiB/s arrived twice in one try of the uploader, and from that clip to the next the bytes were 0.67 to 0.98 of the limit. A file of 200 KiB under 65,536 B/s: 1.45 to 1.77 of the limit, which is 124 to 174 KiB more than the limit allows in that time. |
| The wait with a real worker thread: two files of 1 MiB under 65,536 B/s, a wait of 17.8 s between them, in the three images, over both transports | Three seconds after the first file was uploaded, nothing of the second had been asked for. Switched off then, with 14.8 s of the wait left, the worker ended after 0.005 s. Switched on again, the worker of the new configuration began the second file after 0.015 to 0.063 s. |
| The check with which the review of revision 3 measured the limit, unchanged, on this head: JetPack 6 image, HTTP, nine backlogs | Over a backlog 0.88 to 0.90 of the limit, none above it. The review had measured 0.92 to 485 times the limit, seven of the nine above it. |
| Switched off while a clip of 28.8 MiB is sent at 2 MiB/s | The worker ended after 3.9 to 4.3 s, within the part it was sending. The upload in parts was aborted, the abort carried the expected owner, nothing further was started, and the clip has no upload state. |
| The transfer's abort of an upload in parts | `s3transfer` calls it with the bucket, the key and the upload id only. The handler on `provide-client-params.s3` adds the owner (seen in the request above). |
| A bucket of another owner; a record refused with `SlowDown` | Three tries, each refused, state `pending` with `AccessDenied (CreateMultipartUpload)`. `pending` with `SlowDown (PutObject)`, then `uploaded` at the next round. The refused record was asked for twice in each of its three tries, which is the client's one repeat, and once in the next round. The upload state names neither the bucket nor a key. |
| Beside a thread that stands in for the engine's Python work, as in the cost test above: every clip and the 96 MiB file uploaded again, 433 MB, with no limit set | The uploads ran at 53 to 83 MB/s, and the thread kept 0.82 to 0.96 of its rate at rest, in the three images and over both transports. The stand-in for S3 runs in the same process, so the work of receiving is in that figure. A guard, not a pass mark. |

Found in the follow-up of revision 5, with the built code on the same development machine, in Chromium 153, Firefox 155 and WebKit 26.6:

| What | Result |
|---|---|
| The Kind column against the kind of each row's record, every row of every page, over three clip folders: the check's folder of 51 clips, one of them of a kind without a name; the records of the 192 clips that a device listed; the records that the first producer's publisher writes for its 250 clips | Every row shows the name of its record's kind. In the three folders: 9, 73 and 79 rows read Analyzed frames, 12, 71 and 78 Every frame, 14, 24 and 48 Flagged moment, analyzed frames, and 15, 24 and 45 Flagged moment, every frame. The clip of the kind without a name is listed with the kind of its record. The filter offers the kinds by their names, and each choice lists exactly the clips of that kind. |
| How far the table is wider than its place, with the kinds shown by their names: a page opened in windows 1280, 1440 and 1920 px wide, the navigation open, the check's folder with a clip of a kind without a name as its newest | Nine columns, a device without uploads: 138 to 145 px at 1280; 0 px at 1440 and at 1920. Ten columns, with Cloud: 262 to 270 px at 1280 and 102 to 110 px at 1440; 0 px at 1920. Wherever the table is wider than its place, the Actions column is sticky. The page itself is never wider than the window, and no state word is broken. |
| The same measures in the scripted browser of the first table of this section, run again on the same build, whose folder has no such clip | Nine columns: 134 to 140 px at 1280; 0 px at 1440 and at 1920. Ten columns: 246 to 254 px at 1280 and 86 to 94 px at 1440; 0 px at 1920. The Actions column is sticky wherever the table is wider than its place, and the Download links are in view. The figures differ from the row above by what the rows of the page hold. |
| The Download links in those windows, with neither the table nor the page scrolled sideways | In every case the link of each of the ten rows lies inside the part of the table that shows, and the topmost element at its centre is the link. A click there made the browser ask the device for that clip with `download=true`: at 1280 px for each of the ten rows, at 1440 and 1920 px for the first and the last. Chromium and Firefox began a download, which the check cancelled, and the WebKit build opened the clip. |
| A window made narrower while the page is open, from 1440 px, where the nine columns fit and nothing is sticky, to 1280 px: five times in each browser with the check only reading the page every 50 ms, and five times with it waiting for an animation frame of the page before each reading | Chromium and Firefox: the Actions column is sticky and the links are in view 11 to 103 ms after the change, either way. The WebKit build: 268 to 300 ms after it with the animation frames. With the page only read: 31 to 34 ms in three trials, 322 ms in one and 5.8 s in one, and until then the links are outside the part that shows. The width check makes the same change once with nine columns and once with ten, waiting for animation frames: 44 to 51 ms in Chromium and Firefox, 416 and 352 ms in the WebKit build. A page opened at 1280 px had the column sticky at its first reading in all 15 trials. |
| Narrower windows, nine columns: a page opened in windows 1024, 768, 480 and 320 px wide. At 480 and 320 px the page opens with its navigation over the content, which this change does not touch, and the check closes the navigation first | At 1024, 768 and 480 px the table's place is 624, 368 and 400 px, the table is 394 to 657 px wider, the Actions column is sticky, and the Download link of each of the ten rows is in view and is the topmost element at its centre. At 320 px the place is 240 px, less than the column's 106 to 107 px and 148 px together: the column is not sticky, as Cloudscape's rule has it, and no link is in view until the table is scrolled sideways. The page is never wider than the window. |

The results of the tests of the built code are in `tasks.md`.

Not tested: Safari, a browser on a phone, any device other than the lab's JetPack 6 device, the cost on a device beside a running workflow, and an upload to a real bucket: the device's credentials, the role's grant, the bucket's region and the uplink.

## 17. Traceability

| Requirement | Design | Tests |
|---|---|---|
| 1.1, 1.3, 1.4 | §3.1, §3.2, §4.1 | `test_clip_store.py` |
| 1.2 | §4.1 `ensure_root`, §4.5 | `test_clip_engine_wiring.py`; on a device |
| 1.5, 1.6, 1.7 | §1.2, §3.4 | `test_clip_store.py`; documentation |
| 2.1 to 2.3, 2.5, 2.6 | §3.3, §4.1 `parse_record` | `test_clip_record.py` |
| 2.4 | §4.1 `view`, `open_media` | `test_clip_store.py` |
| 3.1 to 3.8 | §4.1, §4.4 | `test_clip_routes.py`, `test_clip_store.py` |
| 4.1 to 4.7, 4.11 | §4.2, §4.4 | `test_clip_media.py`, `test_clip_routes.py` |
| 4.8 | §1.5 | the two runs of §12 |
| 4.12 | §4.4 | `test_clip_routes.py`; the protocol check of §12 |
| 4.9, 4.10 | §4.2 `_ClipStream` | `test_clip_media.py` |
| 5.1 to 5.6 | §4.1, §4.2, §9 | `test_clip_routes.py`, `test_clip_store.py`, `test_clip_record.py` |
| 6.1 to 6.4 | §1.4, §4.4 | `test_clip_routes.py`; documentation |
| 7.1 to 7.10 | §4.3 | `test_clip_retention.py`; the soak on a device |
| 8.1 to 8.7 | §5.3, §5.4 | `ClipsPanel.test.tsx`, `DeployedWorkflowDetails.clips.test.tsx` |
| 8.8 | §5.2, §5.3 | `clips.test.ts`, `ClipsPanel.test.tsx`; the scripted browser |
| 8.9 | §5.3 | the scripted browser |
| 9.1 to 9.6 | §5.3 | `ClipsPanel.test.tsx`; the scripted browser |
| 10.1 to 10.4 | §5.2, §5.3 | `clips.test.ts`, `ClipsPanel.test.tsx`, `test_clip_routes.py` |
| 11.1 to 11.4 | §4.2, §4.3, §4.5 | `test_clip_media.py`, `test_clip_engine_wiring.py` |
| 11.5 | §12 | on a device |
| 12.1 to 12.6 | §13, §14 | the baselines of §12; review |
| 13.1 to 13.6 | §12 | they are the tests |
| 14.1, 14.2 | §14 | review |
| 15.1, 15.2 | §4.5, §6 | `test_clip_uploader.py`, `test_clip_engine_wiring.py`; the uploader check of §12 |
| 15.3 | §4.4, §4.5, §9 | `test_clip_engine_wiring.py`, `test_clip_routes.py`; the protocol check of §12, with the uploader off and on |
| 16.1 to 16.4 | §6 | `test_clip_uploader.py`; the uploader check of §12 |
| 17.1 to 17.7 | §6 | `test_clip_uploader.py`; the uploader check of §12 for 17.1, 17.4 and 17.6 |
| 18.1 | §4.1, §4.3 | `test_clip_store.py`, `test_clip_retention.py` |
| 18.2 | §4.4, §6 | `test_clip_routes.py`, `test_clip_uploader.py` |
| 18.3 | §5.2, §5.3 | `clips.test.ts`, `ClipsPanel.test.tsx`; the scripted browser |
| 19.1 | §6 | `test_clip_uploader.py`: the client is given no credential; on a device |
| 19.2, 19.3 | §6 | `test_clip_uploader.py` |
| 19.4, 19.5 | §6, §14 | review of `docs/workflow-clips.md` |

## 18. Changes against revision 1, made while building

Revision 1 is the design the implementation plan was written from. Each change is in the sections above, and the requirements were brought in step with it.

| Change | Where | Why |
|---|---|---|
| `endTs` has at most 13 digits | R2.1, §4.1 | The width of a time in the Portal's index keys, and within what a browser's `Date` shows. Revision 1 left it unbounded. |
| A kept string with an unpaired surrogate is `not_utf8` | R2.2, §4.1 | The list route could not write it as UTF-8 and would answer 500. |
| Reason codes for the record file itself: `record_not_regular`, `record_links`, `record_unreadable`, and `too_large` from the file's size | §4.1 | The WARNING of R2.3 names the rule that was broken. |
| `ensure_root` creates the root with `os.mkdir` and nothing above it, and then sets owner and mode | R1.2, §4.1 | Revision 1's order, `create_dda_user_directory` and then `os.makedirs`, creates `/aws_dda` on a machine that is not a device. |
| `view` looks up a media file by its name when the scan missed it, and ignores a record that vanished | §4.1 | Two races between reading a directory and a publish or a removal. |
| A directory under the root whose name cannot be a workflow id is a stray | §4.1 | The glossary's definition of a Stray. |
| The list route contains a store that raises (an empty list) and a housekeeping that raises (`storage: null`) | R3.4, R3.5, §4.4, §7 | R3.5 and R11.3: never a 500. |
| The media route closes the database session before the answer starts | R4.12, §4.4, §9 | Under FastAPI 0.162 each answer in flight kept a connection of the pool, and 16 held answers made every route that reads the database answer 500 (§16). |
| `media.py`: `_Lease`; `CACHE_CONTROL`, `RETRY_AFTER_S`, `BUSY_WARNING_INTERVAL_S`; `parse_range` matches the whole header value | §4.2 | One release for the descriptor and the slot; names for the constants. |
| `retention.py`: `THREAD_NAME`; a folder that a pass emptied waits for a later pass; one INFO line for a changed bound | R7.3, §4.3 | R7.7 asks for 900 s without a change, and a change of the bound should show in the log. |
| The media address carries the local login's token while the token sign-in is off | R9.1, §5.3 | R9.1 asks for the token while sign-in is on. Revision 1 followed `RunResults.tsx`, which covers the token sign-in only. This is the one place where the section does more than the page's image elements do, and it is named here for the review. |
| The clip is started by `play()` when its metadata has loaded, not by the `autoplay` attribute | §5.3 | With the attribute the WebKit build of the test stops after the first frames (§16). Revision 1's element had `autoPlay`, and the early tests had started the clips by script. |
| On an error the alert takes the place of the `video` element, and choosing the clip again loads it again | R9.5, §5.3 | R9.5: in place of a broken picture. Revision 1 put the alert above the element. |
| The page moves so that the picture is in view, and the element's box has the record's shape | R9.1, §5.3 | Without it a part of the picture, with the browser's controls, lay outside the window after a row was chosen (§16). |
| Smaller points of the section: the exports `CLIP_REMOVED_MESSAGE`, `CLIP_NOT_PLAYABLE_MESSAGE` and `ClipPlayer`; the test ids; a minimum width on Faces and Size only; "Any kind" and "Any faces mark"; the "No clips" empty state; Download in the player as a `Button` with `href`; the row's link in a `span` that stops the click | R8.7, §5.3 | Found while building and testing the section. |

## 19. Changes in Part B against the design of revision 2, made while building

Revision 2 held Part B as a design that was complete enough to build. These are the points where the built uploader differs from it, each with its reason. The requirements were brought in step.

| Change | Where | Why |
|---|---|---|
| A key the section does not know switches the upload off | R15.1, §6, §8 | The section holds privacy controls. A misspelt `requireFaceBlur` would otherwise upload the clips it was meant to keep on the device. `ExportConfig`, the pattern, ignores unknown keys. |
| The device's thing name is checked, and without one nothing is uploaded | R15.1, §6 | It is one segment of every key. |
| `pending` is a recorded state, and the upload state has `updatedAt` | R16.4, R17.2, §4.1, §6 | A failed round has to outlast a restart: the next round is 15 minutes after the state was written. The list can then show the reason while the clip is still being tried. |
| No state is written for a clip the section does not select, and `skipped` is not an outcome | R16.4, R17.3, §6 | Another configuration can still select the clip. The list computes `skipped` with its reason for such a clip. |
| The stored reason is S3's error code with the operation, or the error's class, never its message | R18.2, R19.3, §6 | The message of an S3 error names the bucket and the key, which the list must not carry. |
| The transfer runs without threads and with the classic transfer client | R17.1, §6 | With threads the managed transfer may hold ten parts at once, by the library's default. The images carry a second transfer client, and `boto3` says of it that these settings may be ignored. |
| The client adds the expected bucket owner to every request by an event handler | R17.6, §6 | The transfer's own abort of an upload in parts does not pass the caller's extra arguments. |
| A bucket named `dda-inference-results-<account id>` is expected to belong to that account | R17.6, §6 | The product's rule for every device-side upload (`workflow_engine/s3_bucket_owner.py`). |
| The transfer gets nine tenths of `maxBytesPerSecond` | R17.4, §6 | Its limiter lets the first piece of an object go at once. Since revision 4 the worker's wait between clips counts with the same figure (§20). |
| The media is read through a reader that refuses to read after a stop | R15.2, §6 | Switched off, an upload in flight ends at its next part and not at its end, which at the lowest limit can be an hour away. |
| The worker looks at the folders again after each clip | R16.4, §6 | "The newest first" also for a clip that was published while a backlog is uploaded. |
| A state that cannot be written leaves the clip alone for 15 minutes | §6, §7 | "The next scan uploads again" would send the clip every 30 s. |
| `runtime._start_clip_upload` and `runtime.clip_uploads`; `_clip_uploads` in `api.py` | §4.4, §4.5 | The uploader's set-up is contained apart from the housekeeping's, and the list route imports no uploader. |
| The Cloud column shows the reason under the state, the player shows the state too, and the section's description gains a sentence | R18.3, §5.3 | A state such as Skipped needs its reason to be understood. |
| While the Cloud column shows, the Actions column is sticky | §5.3 | Ten columns are wider than a window of 1440 px, and the Download links should not be the part that scrolls out of view. |
| `Property 8` | §11 | The keys are the one place where Part B could write outside what the owner configured. |

## 20. Changes in revision 4, after the review of revision 3

The review of revision 3 measured that the upload exceeded `maxBytesPerSecond` for small clips. These are the changes that followed, each with its reason. Requirement 17.4 was brought in step.

| Change | Where | Why |
|---|---|---|
| The worker waits after each clip until the clip's bytes are within the limit | R17.4, §6 | Revision 3 left the limit to the transfer. Its limiter is made anew for every object and lets the first piece go at once, so clips of one piece followed each other at the speed of the line, and clips of a few pieces went above the limit (§16). |
| The media reader notes when the media first began to be sent | §6 | The wait counts from there. Counted from before the upload, the time in which the client is made and the request is prepared would be given to the next clip. |
| Requirement 17.4 says what the limit bounds: the average from one clip to the next, with the bytes leaving in pieces of about 1 MiB | R17.4 | "SHALL stay within it" promised more than a wait between clips can hold: the S3 client hands a body over in pieces of 1 MiB, each at the speed of the line. |
| The wait counts with the nine tenths that the transfer is limited to | §6 | With the whole limit the worker ran at 0.984 to 0.9999 of it. That leaves no room for the first byte of a clip in parts, which leaves a moment after the part was read, or for a request that the client repeats. |
| The checks of Part B run over HTTPS as well as over HTTP | §12, §16 | A device speaks HTTPS to S3. The client then reads the media once and sends it in pieces of 1 MiB with a checksum trailer. Over HTTP it reads it three times and the limiter works in pieces of 256 KiB, so the limit behaves differently. Revision 3 was measured over HTTP alone. |

## 21. Changes in revision 5, a follow-up before the pull request

The check on a device left two points of the Clips section open, and the owner asked for them to be settled before the pull request. These are the changes, each with its reason. Requirements 8.2, 8.4 and 9.3 were brought in step, and 8.8 and 8.9 are new.

| Change | Where | Why |
|---|---|---|
| The Kind column, the filter by kind and the player show a name in words for the four kinds of the first producer: `clipKindName` | R8.2, R8.4, R8.8, R9.3, §5.2, §5.3 | The column showed the record's label, such as `source-rate-event`, which says nothing to somebody who has not read the producer's documentation. |
| A kind without a name is shown as the record has it | R8.8, §5.2 | `kind` stays a label that any producer may choose (1.3). A clip of another producer is listed like any other. |
| The names are the page's alone: the record, the list route and the uploader's `kinds` keep the label | R8.8, §1.3, §5.2 | The clips that exist keep their records, and a configuration that names a kind stays valid. |
| The filter's choices are in the order of their names, and the text filter looks in the name as well as in the label | R8.4, §5.2 | A user reads and types what the table shows. The label still finds its clips. |
| The Actions column is sticky with the Cloud column and without it | R8.9, §5.3 | In a window of 1280 px the nine columns are wider than their place, and the Download links scrolled out of view (§16). Revision 4 had left that case as it was. |
| Requirement 8.9 leaves out a place narrower than the Actions column and 148 px together | R8.9, §5.3 | Cloudscape does not make a column sticky there. Measured in a window of 320 px, where the table's place is 240 px (§16). |

## 22. Changes in revision 6, at the pull request

Revisions 1 to 5 were written and built before the change was proposed for `main`. These are the changes that the pull request brought, each with its reason. No requirement changes, and no file under `src/` or `test/` does.

| Change | Where | Why |
|---|---|---|
| An entry in `edge-cv-portal/CHANGELOG.md`, the first under "Unreleased" | §14 | The repository enters device features in that change log too. The branch left the file alone until the pull request. |
| The seven backend test files run in the job "Run the suites that need no image", as the step "Workflow clip suites" | R13, §12, §14 | No workflow and no step of the image build ran them, so a later change that broke one would have shown in no check. The job is where the repository runs suites that need no image and that no build runs. The files pass there as they are: under Python 3.11 with the pins of `src/backend/requirements.txt`, without the conftest files, as a user that is not root. |
| The three frontend test files stay outside the repository's checks | R13.3, §12 | No workflow of the repository runs the device web UI's tests. The pull request says so and gives their runs on a development machine. |
| The branch holds `main`, by two merge commits: one before the second build, one before the pull request | §13 | The second build was to be `main` with this change. The pull request is made against the latest `main`, which had changed the change log where the entry goes. Neither time was a file changed on both sides, and neither merge changed a file of this change. |
| The pull request is opened with builds of the JetPack 6 variant alone, and before the second build has run on a device | R12.6, §13, §15 | The owner decided to open it now. Requirement 12.6 is met for JetPack 6 by the first build: it ran on a JetPack 6 device, and it holds everything but the follow-up of revision 5. The second build holds the follow-up and had not been checked on a device when the pull request was opened, so the follow-up was verified on a development machine only. For no other architecture does the change count as verified. What is built or checked on a device before the merge is the owner's call (Q4). |

## 23. Changes in revision 7, after the pull request was opened

The pull request was opened on 2026-12-18 with revision 6. These are the changes since then, each with its reason. No requirement changes, and no file under `src/` or `test/` does.

| Change | Where | Why |
|---|---|---|
| The branch holds `main` by a third merge commit, made after the pull request was opened. It is the first with conflicts: two, both in the comment at the head of `.github/workflows/build-gate-suites.yml` | §14 | After the opening `main` changed the job "Run the suites that need no image" and added two suites to it. Both sides had reworded the two sentences that list the job's suites. The sentences now name the suites of both sides, in the order of the job's steps. No other line of the file was in conflict. |
| The step "Workflow clip suites" runs in the job's virtual environment and installs nothing | R13, §12, §14 | Since that change of `main`, every Python package of the job comes from two lists of exact versions in `.github/build-gate-suites/`, and one virtual environment serves the steps whose tests import the backend's packages. The step had an environment of its own and named its packages on the command line, pytest and Hypothesis without a version. |
| `.github/build-gate-suites/requirements-test-venv.txt` has SQLAlchemy and `greenlet`, and `.github/dependabot.yml` has an entry for SQLAlchemy | R13, §12, §14 | The list had every package that the step needs but SQLAlchemy: two of the seven test files set up a database with the backend's models. SQLAlchemy has the version of `src/backend/requirements.txt`. The list names every dependency, and SQLAlchemy requires `greenlet` on the runner. Dependabot opens no pull request for the list's lines that follow `src/backend/requirements.txt`, and the entry puts SQLAlchemy among them. |
| Two comments count four steps in the job's virtual environment where they counted three: in the workflow file and in `.github/build-gate-suites/requirements-test.txt` | §14 | The step is the fourth. |
| Section 22 and the tasks say of the second build that it had not been checked on a device when the pull request was opened | §22 | They said that it has run on no device. The sentence is about the state at the opening, and it stays true when the build is checked on a device later. |
| The tasks record the repository's checks at the pull request | §12 | The checks ran on this branch for the first time when the pull request was opened, and each succeeded. They run again at every later head of the pull request. |

## 24. Changes in revision 8, after `main` changed the checks' job a second time

Revision 7 was written on 2026-12-18, after the branch had taken in `main` for the third time. On 2026-12-19 `main` changed the job "Run the suites that need no image" again, and the branch took in `main` a fourth time. These are the changes since revision 7, each with its reason. No requirement changes, and no file under `src/` or `test/` does, apart from the test files that `main` itself changed.

| Change | Where | Why |
|---|---|---|
| The branch holds `main` by a fourth merge commit. It has five conflicts, each in a comment: two at the head of `.github/workflows/build-gate-suites.yml` and three in `.github/build-gate-suites/requirements-test-venv.txt` | §14 | `main` gave the job a step of its own, "dda_triton suites", which runs in the job's virtual environment, and gave the list of that environment four packages for it. Both sides had reworded the two sentences that list the job's suites and the sentence that lists the steps of the virtual environment, and each had put a note on a package of its own step at the same two places of the list. The sentences name the suites and the steps of both sides, in the order of the job's steps, and both notes stand at each place. No step and no package line was in conflict. |
| Two comments count five steps in the job's virtual environment where `main` counts four: in the workflow file and in `.github/build-gate-suites/requirements-test.txt` | §14 | Each side had changed the count from three to four, in the same words, for its own step. Git took the two changes for one, and the merge left four where five steps run in the environment. |
| Section 12 names the one step of the job that loads the conftest files | §12 | It said that the job's other steps run with `--noconftest`. The step that `main` added runs without it. |
