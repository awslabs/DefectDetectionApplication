# Clips of deployed workflows

A process on a device can turn a deployed workflow's runs into video clips, for
example a clip per pass of a part with the detections drawn in. LocalServer
does not make such clips. It gives them one place on the device, lists them,
plays them in the device web interface, and keeps that place within a size you
can set.

This page is for the author of a clip producer and for whoever operates the
device. What a user sees is described in the user guide,
[22.7 Deployed workflows and deployed models](user-guide/22-device-web-ui.md#227-deployed-workflows-and-deployed-models).

## What it is and what it is not

- **It is** a folder per workflow under `/aws_dda/clips`, a small JSON record
  beside each clip, two routes of the device API, a **Clips** section on the
  deployed workflow's page, and a housekeeping pass that bounds the folder.
- **It is not** a recorder. Nothing in LocalServer writes a clip, converts
  one, looks at its picture or blurs anything in it.
- **Clips stay on the device.** LocalServer uploads no clip, and the Portal
  does not list or play them.
- **Clips belong to the workflow, not to one version of it.** Every deployed
  version of a workflow lists the same clips, and they stay when a version is
  replaced or the workflow is removed. Only the housekeeping removes them.

## The clip folder

```
/aws_dda/clips/                 the clip root, created by LocalServer
    <workflow id>/              one folder per workflow, created by the publisher
        <clip id>.mp4           the media file
        <clip id>.json          the record, at most 8,192 bytes
        .<anything>             a file being written: never listed, never served
```

- `<workflow id>` is the workflow's id as the device shows it on the deployed
  workflow's page (**Workflow**), unchanged. It is the same for every version.
- `<clip id>` is chosen by the publisher. It matches
  `[A-Za-z0-9][A-Za-z0-9_-]{0,127}` in full, so it is one file-name stem and
  one URL path segment. It must be unique within the workflow's folder.

## Publishing a clip

1. Create `/aws_dda/clips/<workflow id>/` if it is absent. Do this for every
   clip: LocalServer removes a folder that has been empty for 15 minutes.
2. Write the media to `.<clip id>.mp4.tmp` in that folder, then rename it to
   `<clip id>.mp4`.
3. Write the record to `.<clip id>.json.tmp` in that folder, then rename it to
   `<clip id>.json`.

The record goes last, so the clip is published at one instant: the second
rename. LocalServer lists it at the next request, and the page asks every 10
seconds.

```sh
folder="/aws_dda/clips/<workflow id>"
mkdir -p "$folder"
cp clip.mp4 "$folder/.<clip id>.mp4.tmp"
mv "$folder/.<clip id>.mp4.tmp" "$folder/<clip id>.mp4"
cp record.json "$folder/.<clip id>.json.tmp"
mv "$folder/.<clip id>.json.tmp" "$folder/<clip id>.json"
```

Rules for a publisher:

- **Never change a file after its rename.** To replace a clip, publish it under
  a new clip id.
- **Publish copies, not links.** A symbolic link is never followed, and a file
  with a second hard link is not listed or served. Keep no hard link to a
  published file.
- **Publish what a browser plays:** MP4 with H.264 video in the `yuv420p` pixel
  format and the index at the front of the file (`-movflags +faststart` in
  FFmpeg). LocalServer does not check this. A clip a browser cannot decode
  shows a message in the player, and its download link still works.
- **State times on the device's clock.**

## The record

The record is a UTF-8 JSON object with the schema name `dda.clip.v1`.

| Field | Required | Type and limits |
|---|---|---|
| `schema` | yes | the string `dda.clip.v1` |
| `clipId` | yes | the clip id, equal to the file's name without `.json` |
| `workflowId` | yes | equal to the name of the folder |
| `startTs`, `endTs` | yes | whole epoch milliseconds of the first and the last frame, `0 < startTs <= endTs`, at most 3,600,000 apart, of at most 13 digits |
| `durationS` | yes | the playing time of the media in seconds, a number above 0 and at most 3,600 |
| `file.name` | yes | `<clip id>.mp4` |
| `file.bytes` | yes | the size of the media file, a whole number of at least 1 |
| `file.sha256` | yes | the SHA-256 of the media file, 64 lowercase hexadecimal characters |
| `file.width`, `file.height` | no | whole numbers, 1 to 7,680 and 1 to 4,320 |
| `file.codec` | no | a string of at most 32 characters |
| `file.fps` | no | a number above 0 and at most 240 |
| `registrationId` | no | the deployed version that made the clip, `<workflow id>:<version>`, at most 384 characters |
| `kind` | no | a label for the sort of clip, `[a-z0-9][a-z0-9-]{0,31}` in full |
| `title` | no | a string of 1 to 120 characters |
| `faceBlur` | no | `true`, `false` or `null` |
| `events.count` | no | how many intervals the publisher flagged in the clip, a whole number from 0 to 100,000 |
| `events.labels` | no | at most 8 strings of 1 to 40 characters |
| `attributes` | no | at most 16 objects `{"label", "value"}`, the label 1 to 40 characters and the value at most 120 |
| `producer.name`, `producer.version` | no | strings of at most 64 and 32 characters |

- A whole number is a JSON number without a fraction or an exponent. `true`
  and `false` are not numbers.
- No string may hold a control character, and every string must be writable
  as UTF-8.
- A field the table does not name is ignored and is not returned.
- `clipId`, `startTs`, `endTs`, `durationS` and `file.*` carry the names and
  the limits of the Portal's `clip_ready` event.
- LocalServer does not compare the media with `file.sha256`. It requires the
  media file's size to equal `file.bytes`.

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
           "sha256": "<64 hex characters>", "width": 1920, "height": 1080,
           "codec": "h264", "fps": 59.94},
  "faceBlur": true,
  "events": {"count": 2, "labels": ["crawling", "lying"]},
  "attributes": [{"label": "Speed unit", "value": "px/s"},
                 {"label": "Scale", "value": "assumed"}],
  "producer": {"name": "example-producer", "version": "1.0.0"}
}
```

A record that breaks a rule is not listed or served. The list route counts it
in `skipped`, and LocalServer logs one warning for that version of the file
with the file's name and the rule, for example `media_size` when the media
file's size differs from `file.bytes`.

## Who may write

- **Processes on the device that run as root or with the group
  `dda_admin_group`.** The clip root is owned by
  `dda_admin_user:dda_admin_group` with mode 770, as the other data folders
  under `/aws_dda`. The device's default user is a member of that group.
- **No route of the device API writes a clip.** A producer needs no credential
  of the device API, also when sign-in is on.
- **A producer in a container** gets the folder as a volume and the group as a
  supplementary group, and publishes into `/clips/<workflow id>/`:

  ```sh
  docker run --group-add "$(getent group dda_admin_group | cut -d: -f3)" \
    -v /aws_dda/clips:/clips <image>
  ```

- LocalServer creates the clip root when the workflow engine starts. When the
  LocalServer component starts, its start script sets the owner and the mode
  of everything under the root again, so a folder a publisher created stays
  writable for the group.

Whoever may write to the folder decides what LocalServer lists there. It reads
everything in the folder as untrusted input: it follows no link, serves only
regular files with one link that lie directly in a workflow's folder, reads at
most 8,193 bytes of a record, and always answers with the type `video/mp4`.

## What LocalServer removes

A housekeeping pass runs every 60 seconds.

- **Clips over the bound.** While everything under `/aws_dda/clips` occupies
  more than the bound, the pass removes published clips, the one with the
  lowest `startTs` first, over all workflows.
- **Clips over 2,000 in one folder.** The oldest go until 2,000 remain.
- **Anything that is not part of a published clip,** once neither its content
  nor its directory entry has changed for 15 minutes: a file left by a
  publisher that stopped half way, a record without its media, a media file
  without a valid record, a link, a subdirectory, any other name.
- **A workflow's folder** that has been empty for 15 minutes.

A clip that is removed while it plays is sent to the end of the request in
progress. The player then says that the clip was removed.

There is no rule by age. A clip stays until the bound removes it.

## The bound and how to change it

All files under `/aws_dda/clips` together stay within **8 GiB** by default.
Files that are still being written count as well.

The bound is `workflowClips.retentionBytes` in the LocalServer component's
configuration, a whole number of bytes from 67,108,864 (64 MiB) to
1,099,511,627,776 (1 TiB). Set it with a configuration-only Greengrass
deployment revision that merges the value, and remove it with a reset:

```json
{"workflowClips": {"retentionBytes": 17179869184}}
```

- LocalServer reads the configuration every 5 seconds, and the next
  housekeeping pass applies the value. No restart is needed.
- A value that is absent, is not a whole number or is out of range means the
  default, with one warning in the LocalServer log that names the value. No
  value switches the bound off.
- The Clips section states the bound in force and the bytes in use.

## The two routes

| Route | Answer |
|---|---|
| `GET /workflows/registrations/<registration id>/clips` | `{workflowId, total, clips, skipped, storage}`. `clips` holds the published clips of the registration's workflow, newest first: each record without `schema` and `workflowId`, plus `publishedAt`, the modification time of the record in epoch milliseconds. `limit` (default and maximum 2,000) returns the newest. `storage` is `{limitBytes, usedBytes}`; `usedBytes` is `null` before the first housekeeping pass. 404 for an unknown registration. |
| `GET /workflows/registrations/<registration id>/clips/<clip id>/media` | The media file as `video/mp4`, with byte ranges: 200 for the whole file, 206 for one range (`Range: bytes=<first>-<last>`, `bytes=<first>-` or `bytes=-<length>`), 416 for a range outside the file. `download=true` answers `Content-Disposition: attachment`. 404 `Clip not found` when the registration is unknown, the clip id is not a clip id, or the clip is not published. 503 with `Retry-After: 2` while 16 clips are being sent. |

The list route takes the credential as every other route of the device API
does. The media route takes it as the `token` query parameter, as the routes
that serve the pictures of a run do, because a `video` element cannot send a
header.

## Who can list and play clips

Clips are behind the same sign-in as the rest of the device API. **On a device
with open access, anyone who can reach the device API can list and play clips,
as they can view the pictures of the runs today.** Enable local login or the
token sign-in of the station to restrict both.

## Faces

Each listed clip is marked **Blurred**, **Not blurred** or **Not stated**,
from `faceBlur` in its record. The mark is what the clip's producer recorded.
LocalServer passes it through and does not look at the picture. The pictures
of the workflow's runs are not blurred, whatever a clip's mark says.
