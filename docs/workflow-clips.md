# Clips of deployed workflows

A process on a device can turn a deployed workflow's runs into video clips, for
example a clip per pass of a part with the detections drawn in. LocalServer
does not make such clips. It gives them one place on the device, lists them,
plays them in the device web interface, and keeps that place within a size you
can set. When you turn it on, it also uploads them to an S3 bucket.

This page is for the author of a clip producer and for whoever operates the
device. What a user sees is described in the user guide,
[22.7 Deployed workflows and deployed models](user-guide/22-device-web-ui.md#227-deployed-workflows-and-deployed-models).

## What it is and what it is not

- **It is** a folder per workflow under `/aws_dda/clips`, a small JSON record
  beside each clip, two routes of the device API, a **Clips** section on the
  deployed workflow's page, and a housekeeping pass that bounds the folder.
- **It is not** a recorder. Nothing in LocalServer writes a clip, converts
  one, looks at its picture or blurs anything in it.
- **Clips stay on the device until you turn the upload on.** The upload is
  off by default, and a device sends no clip anywhere while it is off
  ([Uploading clips](#uploading-clips)). The Portal does not list or play
  clips yet.
- **Clips belong to the workflow, not to one version of it.** Every deployed
  version of a workflow lists the same clips, and they stay when a version is
  replaced or the workflow is removed. Only the housekeeping removes them.

## The clip folder

```
/aws_dda/clips/                 the clip root, created by LocalServer
    <workflow id>/              one folder per workflow, created by the publisher
        <clip id>.mp4           the media file
        <clip id>.json          the record, at most 8,192 bytes
        <clip id>.upload.json   the upload state, written by LocalServer when it uploads clips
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
- **Leave `<clip id>.upload.json` to LocalServer.** It records whether the
  clip was uploaded, counts as a part of the clip and is removed with it.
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
| `kind` | no | a label for the sort of clip, `[a-z0-9][a-z0-9-]{0,31}` in full ([Kinds](#kinds)) |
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
  lowest `startTs` first, over all workflows. A clip's upload state goes with
  it. A clip that is removed before it was uploaded is not uploaded.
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

## Uploading clips

LocalServer can copy published clips to an S3 bucket, so that they can be
listed and played away from the device. **The upload is off until you
configure it,** and a device that has not turned it on starts nothing for it
and sends nothing.

> **An upload puts footage of people into the cloud.** Whoever can read the
> bucket can watch the clips. Turn the upload on only for a bucket you chose,
> and use the controls below: the switch itself, `kinds`, `requireFaceBlur`,
> and the bucket's expiry rule. `requireFaceBlur` relies on the mark that the
> clip's producer recorded. LocalServer does not look at the picture.

### Turning it on

The upload is the `upload` object of `workflowClips` in the LocalServer
component's configuration. Set it with a configuration-only Greengrass
deployment revision that merges it, as for the bound:

```json
{"workflowClips": {"upload": {
  "enabled": true,
  "bucket": "<bucket name>",
  "prefix": "dda-telemetry/clips/<use case id>/",
  "requireFaceBlur": true
}}}
```

| Key | Required | Value | Default |
|---|---|---|---|
| `enabled` | yes | `true` to upload, `false` to stop | off |
| `bucket` | yes | the bucket's name | none |
| `prefix` | yes | a key prefix of at most 256 bytes that ends in `/` | none |
| `bucketOwner` | no | the twelve digits of the account that owns the bucket. Every request then fails unless that account owns it. | none. A bucket named `dda-inference-results-<account id>` is always expected to belong to the account in its name. |
| `kinds` | no | 1 to 16 kind labels: only clips whose record has one of these kinds are uploaded | every kind |
| `requireFaceBlur` | no | `true`: only clips whose record has `faceBlur: true` are uploaded | `false` |
| `maxAgeHours` | no | a whole number from 1 to 720: only clips that began at most this long ago are uploaded | 24 |
| `maxClipBytes` | no | a whole number from 1,048,576 to 2,147,483,648: a larger clip is not uploaded | 268,435,456 |
| `maxBytesPerSecond` | no | a whole number of at least 65,536: the most bytes a second the upload sends, as an average from one clip to the next (below) | no limit |

- LocalServer reads the configuration every 5 seconds and follows a change
  without a restart. Switched off, it starts no further object, and an upload
  in flight ends at its next part of 8 MiB. Remove the section with a reset,
  or set `enabled` to `false`.
- **Anything that is not valid switches the upload off,** with one warning in
  the LocalServer log that names the key: a missing `bucket` or `prefix`, a
  value outside its limits, and also a key the table does not name. A misspelt
  `requireFaceBlur` therefore uploads nothing.
- The device needs its thing name, which Greengrass gives the component.
- **`maxBytesPerSecond` bounds an average, not every moment.** LocalServer
  begins the next clip only when the bytes of the clip before, counted once
  for every try, divided by the time since they began to leave, are within
  the limit. It aims at nine tenths of the limit, so a backlog goes at about
  that rate. It does not smooth the traffic: a clip leaves in pieces of about
  1 MiB, each as fast as the line carries it, with pauses between them, and
  a clip of less than 1.25 MiB leaves in one piece. At the lowest limit that
  is one piece about every 18 seconds.

### What is uploaded, and where to

For each clip it selects, LocalServer puts two objects:

```
<prefix><thing name>/<workflow id>/<yyyy-mm-dd>/<clip id>.mp4
<prefix><thing name>/<workflow id>/<yyyy-mm-dd>/<clip id>.json
```

- `<yyyy-mm-dd>` is the UTC date of the clip's `startTs`. With the prefix
  `dda-telemetry/clips/<use case id>/` this is the Portal's layout for clips.
- The media goes first, with the content type `video/mp4` and its SHA-256 as
  the object metadata `sha256`. The `.json` object is the clip's validated
  record with `deviceId`, the thing name, and `uploadedAt` added.
- **Selection.** Published clips that have not been uploaded, that began at
  most `maxAgeHours` ago, whose kind is in `kinds` when that is given, and
  whose `faceBlur` is `true` when `requireFaceBlur` is set. The newest goes
  first, one object at a time.
- **Before a clip is sent** LocalServer computes the SHA-256 of its media
  file. A file that does not have the hash of its record is not uploaded.
- The media is sent in parts of 8 MiB, one at a time.

### What the device records

LocalServer writes the outcome beside the clip, as `<clip id>.upload.json`,
and the list route and the **Cloud** column of the Clips section show it:

| State | Meaning |
|---|---|
| `pending` | The clip waits for its upload. With a reason: the last attempt failed, and the clip is tried again. |
| `uploaded` | Both objects are in the bucket. `uploadedAt` says since when. |
| `failed` | The clip is not uploaded and is not tried again: its file does not have the hash of its record (`sha256_mismatch`), or its uploads kept failing until the configuration no longer selected it. |
| `skipped` | The configuration does not upload this clip: `kind`, `face_blur`, `too_old` or `too_large`. |

- **A failure is tried again.** Each object is tried three times, with waits
  of 5, 30 and 120 seconds. A clip that still fails is tried again every 15
  minutes for as long as the configuration selects it.
- **The reason of a failure** is S3's error code with the operation, such as
  `AccessDenied (PutObject)`, or the kind of error. The full text of an error
  is in the LocalServer log. Neither the list nor the upload state names the
  bucket or a key.
- While the upload is on, LocalServer logs one line every 10 minutes with the
  clips uploaded, failed, skipped and pending and the bytes sent.
- A clip that was uploaded is not uploaded again, also after the section
  changes. A clip that was skipped is not settled: a later configuration can
  still select it.

### What the upload needs from the account

LocalServer changes nothing in the account. Before you turn the upload on,
make sure of these:

- **The device's role may put objects under the prefix.** The upload uses the
  credentials the LocalServer component already gets through the Greengrass
  token exchange, so the token exchange role needs `s3:PutObject` on
  `<bucket>/<prefix>*`, and `s3:AbortMultipartUpload` on the same keys so that
  an upload that is cut short leaves no parts. The upload stores no
  credential.
- **The bucket expires what is uploaded.** Add a lifecycle rule that expires
  objects under the prefix after the time you want to keep footage, and one
  that removes incomplete multipart uploads. LocalServer never deletes an
  uploaded object: removing a clip from the device leaves its copy in the
  bucket until the rule removes it.
- **The bucket's owner.** Set `bucketOwner` when the bucket's name is one that
  somebody else could have created first.
- Every device of an account that shares the role can write under the prefix
  of every other. Use a separate account where that matters.

## The two routes

| Route | Answer |
|---|---|
| `GET /workflows/registrations/<registration id>/clips` | `{workflowId, total, clips, skipped, storage}`. `clips` holds the published clips of the registration's workflow, newest first: each record without `schema` and `workflowId`, plus `publishedAt`, the modification time of the record in epoch milliseconds. While the upload is configured, each entry also has `upload`: `state` (`pending`, `uploaded`, `failed` or `skipped`), `uploadedAt` (epoch milliseconds or `null`) and a `reason` when there is one. `limit` (default and maximum 2,000) returns the newest. `storage` is `{limitBytes, usedBytes}`; `usedBytes` is `null` before the first housekeeping pass. 404 for an unknown registration. |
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

## Kinds

`kind` is a label that the clip's producer chooses. The Clips section shows a
name in words for the four kinds below: in its **Kind** column, in its filter
by kind and in the player. It shows any other kind as the record has it, and
lists the clip like any other.

| `kind` | Shown as | For a clip |
|---|---|---|
| `source-rate` | Every frame | with every frame of the source, at the source's frame rate |
| `analyzed` | Analyzed frames | of the frames the workflow analyzed, and no others |
| `source-rate-event` | Flagged moment, every frame | around one flagged interval, cut from a clip with every frame |
| `analyzed-event` | Flagged moment, analyzed frames | around one flagged interval, cut from a clip of the analyzed frames |

The names are the page's alone. The record, the list route and the upload's
`kinds` keep the label: to upload only the clips shown as **Every frame**,
set `kinds` to `["source-rate"]`.

## Faces

Each listed clip is marked **Blurred**, **Not blurred** or **Not stated**,
from `faceBlur` in its record. The mark is what the clip's producer recorded.
LocalServer passes it through and does not look at the picture. The pictures
of the workflow's runs are not blurred, whatever a clip's mark says. The
upload's `requireFaceBlur` uses the same mark.
