/*
 *
 * Copyright 2025 Amazon Web Services, Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an "AS IS" BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 *
 */

/**
 * Pure presentational logic for the Clips section of a deployed workflow's
 * page (deployed-workflow-clip-playback Requirements 8.2, 8.4, 8.8, 10.1
 * and 18.3). Free of React and the DOM, as `presentation.ts` and
 * `detections.ts` beside it.
 */
import type {
  WorkflowClip,
  WorkflowClipUpload,
} from "api/WorkflowRegistrationAPI";

/** What a clip's record states about the face blur. */
export type FacesMark = "blurred" | "not-blurred" | "not-stated";

/** The value shown for something a clip's record does not have. */
const ABSENT = "-";

/**
 * The faces mark of a clip: `blurred` when its record has `faceBlur: true`,
 * `not-blurred` when it has `faceBlur: false`, and `not-stated` when the
 * field is absent, null or anything else.
 */
export function facesMark(clip: WorkflowClip): FacesMark {
  if (clip.faceBlur === true) {
    return "blurred";
  }
  if (clip.faceBlur === false) {
    return "not-blurred";
  }
  return "not-stated";
}

/** Cloudscape status-indicator props for a faces mark. */
export function facesIndicator(mark: FacesMark): {
  type: "success" | "warning" | "pending";
  text: string;
} {
  switch (mark) {
    case "blurred":
      return { type: "success", text: "Blurred" };
    case "not-blurred":
      return { type: "warning", text: "Not blurred" };
    case "not-stated":
    default:
      return { type: "pending", text: "Not stated" };
  }
}

/**
 * A playing time as minutes and seconds, with hours when there are any:
 * 8 is "0:08", 77.4 is "1:17", 3725 is "1:02:05". The seconds are cut, not
 * rounded, as a player's own time display does.
 */
export function formatClipLength(seconds: number): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) {
    return ABSENT;
  }
  const whole = Math.floor(seconds);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const rest = String(whole % 60).padStart(2, "0");
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${rest}`;
  }
  return `${minutes}:${rest}`;
}

/**
 * A size in bytes with a binary unit: "428 KB", "11.8 MB", "8.0 GB". A
 * value that would show as 1024 of a unit moves to the next one.
 */
export function formatClipBytes(bytes: number): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) {
    return ABSENT;
  }
  if (bytes < 1024) {
    return `${Math.round(bytes)} B`;
  }
  if (Math.round(bytes / 1024) < 1024) {
    return `${Math.round(bytes / 1024)} KB`;
  }
  const megabytes = (bytes / 1024 ** 2).toFixed(1);
  if (Number(megabytes) < 1024) {
    return `${megabytes} MB`;
  }
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

/** What a clip is called in the list: its title, else its id. */
export function clipLabel(clip: WorkflowClip): string {
  return clip.title || clip.clipId;
}

/**
 * The version of the workflow that made a clip: what follows the last ":"
 * of its `registrationId`, or "-" when the record does not name one.
 */
export function clipVersion(clip: WorkflowClip): string {
  const registrationId = clip.registrationId ?? "";
  const separator = registrationId.lastIndexOf(":");
  const version = separator >= 0 ? registrationId.slice(separator + 1) : "";
  return version || ABSENT;
}

/**
 * What a clip's producer flagged in it: the count with the labels, such as
 * "2 (crawling, lying)", the count alone, the labels alone, or "-" when the
 * record has neither.
 */
export function flaggedText(clip: WorkflowClip): string {
  const count = clip.events?.count;
  const labels = (clip.events?.labels ?? []).join(", ");
  if (count === undefined) {
    return labels || ABSENT;
  }
  return labels ? `${count} (${labels})` : String(count);
}

/**
 * The kinds the page has a name for, with the name it shows: the kinds the
 * first clip producer writes. The record, the list route and the upload's
 * `kinds` keep the kind itself.
 */
const KIND_NAMES = new Map<string, string>([
  ["source-rate", "Every frame"],
  ["analyzed", "Analyzed frames"],
  ["source-rate-event", "Flagged moment, every frame"],
  ["analyzed-event", "Flagged moment, analyzed frames"],
]);

/**
 * What the page shows for a clip's kind: its name in words when the page
 * knows the kind, the kind as the record has it when it does not, and "-"
 * when the record has none.
 */
export function clipKindName(kind: string | undefined): string {
  if (!kind) {
    return ABSENT;
  }
  return KIND_NAMES.get(kind) ?? kind;
}

/**
 * The kinds the clips have, each once, in the order of the names the page
 * shows for them.
 */
export function clipKinds(clips: WorkflowClip[]): string[] {
  const kinds = new Set<string>();
  clips.forEach((clip) => {
    if (clip.kind) {
      kinds.add(clip.kind);
    }
  });
  const byName = (a: string, b: string): number => {
    const [nameA, nameB] = [clipKindName(a), clipKindName(b)];
    if (nameA === nameB) {
      return 0;
    }
    return nameA < nameB ? -1 : 1;
  };
  return Array.from(kinds).sort(byName);
}

/**
 * The clips of one kind and of one faces mark; `null` leaves a choice open.
 * The order of the clips is kept.
 */
export function filterClips(
  clips: WorkflowClip[],
  filter: { kind: string | null; faces: FacesMark | null },
): WorkflowClip[] {
  return clips.filter(
    (clip) =>
      (filter.kind === null || clip.kind === filter.kind) &&
      (filter.faces === null || facesMark(clip) === filter.faces),
  );
}

/**
 * Whether a clip matches the text filter: the text, whatever its case,
 * occurs in the title, the clip id, the kind as the record has it or as the
 * page shows it, or one of the labels. An empty text matches every clip.
 */
export function clipMatchesText(clip: WorkflowClip, text: string): boolean {
  const wanted = text.trim().toLowerCase();
  if (!wanted) {
    return true;
  }
  return [
    clip.title,
    clip.clipId,
    clip.kind,
    clip.kind ? clipKindName(clip.kind) : undefined,
    ...(clip.events?.labels ?? []),
  ]
    .filter((value): value is string => typeof value === "string")
    .some((value) => value.toLowerCase().includes(wanted));
}

/**
 * Whether the device says anything about the upload of these clips, which
 * it does only while the upload is configured on it.
 */
export function clipsCarryUpload(clips: WorkflowClip[]): boolean {
  return clips.some((clip) => Boolean(clip.upload));
}

/** Cloudscape status-indicator props for the state of a clip's upload. */
export function uploadIndicator(upload: WorkflowClipUpload): {
  type: "success" | "pending" | "error" | "stopped" | "info";
  text: string;
} {
  switch (upload.state) {
    case "uploaded":
      return { type: "success", text: "Uploaded" };
    case "pending":
      return { type: "pending", text: "Pending" };
    case "failed":
      return { type: "error", text: "Failed" };
    case "skipped":
      return { type: "stopped", text: "Skipped" };
    default:
      // A state a newer device knows and this page does not.
      return { type: "info", text: String(upload.state) };
  }
}

/** The reasons the device itself gives, in words. */
const UPLOAD_REASONS = new Map<string, string>([
  ["too_old", "older than the upload window"],
  ["face_blur", "not marked as blurred"],
  ["kind", "its kind is not uploaded"],
  ["too_large", "larger than the upload limit"],
  ["sha256_mismatch", "the file differs from its record"],
]);

/**
 * Why a clip is not uploaded, in words: the device's own reasons are
 * spelt out, and any other reason, such as the storage service's error
 * code, is shown as the device recorded it. Empty when there is none.
 */
export function uploadReasonText(upload: WorkflowClipUpload): string {
  const reason = typeof upload.reason === "string" ? upload.reason : "";
  return UPLOAD_REASONS.get(reason) ?? reason;
}
