/*
 * Tests for the pure helpers of the Clips section
 * (deployed-workflow-clip-playback Requirements 8.2, 8.4, 8.8, 10.1, 13.3
 * and 18.3): the three faces marks, lengths and sizes at their edges, the
 * label, the version, the flagged text, the kinds and their names, the two
 * filters and the state of a clip's upload.
 */
import type {
  WorkflowClip,
  WorkflowClipUpload,
} from "api/WorkflowRegistrationAPI";
import {
  clipKindName,
  clipKinds,
  clipLabel,
  clipMatchesText,
  clipVersion,
  clipsCarryUpload,
  facesIndicator,
  facesMark,
  filterClips,
  flaggedText,
  formatClipBytes,
  formatClipLength,
  uploadIndicator,
  uploadReasonText,
} from "./clips";

function clip(overrides: Partial<WorkflowClip> = {}): WorkflowClip {
  return {
    clipId: "20261211T220510Z_pass-023",
    startTs: 1797026710000,
    endTs: 1797026787377,
    durationS: 77.377,
    file: {
      name: "20261211T220510Z_pass-023.mp4",
      bytes: 30180881,
      sha256: "ab".repeat(32),
    },
    publishedAt: 1797026790000,
    ...overrides,
  };
}

describe("facesMark and facesIndicator (Requirement 10.1)", () => {
  it("is Blurred for faceBlur true", () => {
    expect(facesMark(clip({ faceBlur: true }))).toBe("blurred");
    expect(facesIndicator("blurred")).toEqual({
      type: "success",
      text: "Blurred",
    });
  });

  it("is Not blurred for faceBlur false", () => {
    expect(facesMark(clip({ faceBlur: false }))).toBe("not-blurred");
    expect(facesIndicator("not-blurred")).toEqual({
      type: "warning",
      text: "Not blurred",
    });
  });

  it("is Not stated when the field is absent or null", () => {
    expect(facesMark(clip())).toBe("not-stated");
    expect(facesMark(clip({ faceBlur: null }))).toBe("not-stated");
    expect(facesIndicator("not-stated")).toEqual({
      type: "pending",
      text: "Not stated",
    });
  });

  it("is Not stated for anything that is not a boolean", () => {
    for (const value of ["true", "false", 1, 0, "", {}, []]) {
      const odd = clip({ faceBlur: value as unknown as boolean });
      expect(facesMark(odd)).toBe("not-stated");
    }
  });
});

describe("formatClipLength", () => {
  it.each([
    [0, "0:00"],
    [0.43, "0:00"],
    [8, "0:08"],
    [59.99, "0:59"],
    [60, "1:00"],
    [77.4, "1:17"],
    [77.377, "1:17"],
    [599, "9:59"],
    [600, "10:00"],
    [3599.9, "59:59"],
    [3600, "1:00:00"],
    [3725, "1:02:05"],
    [36000, "10:00:00"],
  ])("formats %p s as %p", (seconds, expected) => {
    expect(formatClipLength(seconds)).toBe(expected);
  });

  it("shows - for what is not a length", () => {
    for (const value of [-1, NaN, Infinity, undefined, null, "77"]) {
      expect(formatClipLength(value as unknown as number)).toBe("-");
    }
  });
});

describe("formatClipBytes", () => {
  it.each([
    [0, "0 B"],
    [1, "1 B"],
    [1023, "1023 B"],
    [1024, "1 KB"],
    [438000, "428 KB"],
    [1024 * 1023, "1023 KB"],
    [1024 * 1024 - 1, "1.0 MB"],
    [1024 * 1024, "1.0 MB"],
    [12373000, "11.8 MB"],
    [30180881, "28.8 MB"],
    [64 * 1024 * 1024, "64.0 MB"],
    [1024 ** 3 - 1, "1.0 GB"],
    [1024 ** 3, "1.0 GB"],
    [3113851290, "2.9 GB"],
    [8 * 1024 ** 3, "8.0 GB"],
    [1024 ** 4, "1024.0 GB"],
  ])("formats %p bytes as %p", (bytes, expected) => {
    expect(formatClipBytes(bytes)).toBe(expected);
  });

  it("shows - for what is not a size", () => {
    for (const value of [-1, NaN, Infinity, undefined, null, "12"]) {
      expect(formatClipBytes(value as unknown as number)).toBe("-");
    }
  });
});

describe("clipLabel", () => {
  it("is the title when the record has one, else the clip id", () => {
    expect(clipLabel(clip({ title: "Conveyor loop, pass 23" }))).toBe(
      "Conveyor loop, pass 23",
    );
    expect(clipLabel(clip())).toBe("20261211T220510Z_pass-023");
  });
});

describe("clipVersion", () => {
  it("is what follows the last colon of the registration id", () => {
    expect(clipVersion(clip({ registrationId: "wf-people:3" }))).toBe("3");
    expect(clipVersion(clip({ registrationId: "a:b:12" }))).toBe("12");
  });

  it("is - when the record names no registration or no version", () => {
    expect(clipVersion(clip())).toBe("-");
    expect(clipVersion(clip({ registrationId: "wf-people" }))).toBe("-");
    expect(clipVersion(clip({ registrationId: "wf-people:" }))).toBe("-");
  });
});

describe("flaggedText", () => {
  it("is - when the record says nothing", () => {
    expect(flaggedText(clip())).toBe("-");
    expect(flaggedText(clip({ events: {} }))).toBe("-");
    expect(flaggedText(clip({ events: { labels: [] } }))).toBe("-");
  });

  it("is the count, with the labels when there are any", () => {
    expect(flaggedText(clip({ events: { count: 0 } }))).toBe("0");
    expect(flaggedText(clip({ events: { count: 0, labels: [] } }))).toBe("0");
    expect(flaggedText(clip({ events: { count: 3 } }))).toBe("3");
    expect(
      flaggedText(
        clip({ events: { count: 2, labels: ["crawling", "lying"] } }),
      ),
    ).toBe("2 (crawling, lying)");
  });

  it("is the labels alone when the record has no count", () => {
    expect(flaggedText(clip({ events: { labels: ["crawling"] } }))).toBe(
      "crawling",
    );
  });
});

describe("clipKindName (Requirement 8.8)", () => {
  it("names each kind the page knows in words", () => {
    expect(clipKindName("source-rate")).toBe("Every frame");
    expect(clipKindName("analyzed")).toBe("Analyzed frames");
    expect(clipKindName("source-rate-event")).toBe(
      "Flagged moment, every frame",
    );
    expect(clipKindName("analyzed-event")).toBe(
      "Flagged moment, analyzed frames",
    );
  });

  it("shows a kind it does not know as the record has it", () => {
    expect(clipKindName("timelapse")).toBe("timelapse");
    expect(clipKindName("source-rate-events")).toBe("source-rate-events");
    expect(clipKindName("analyzed-2")).toBe("analyzed-2");
  });

  it("shows - for a record without a kind", () => {
    expect(clipKindName(undefined)).toBe("-");
    expect(clipKindName("")).toBe("-");
  });
});

describe("clipKinds", () => {
  it("lists each kind once and leaves clips without a kind out", () => {
    const clips = [
      clip({ kind: "source-rate" }),
      clip({ kind: "analyzed" }),
      clip(),
      clip({ kind: "source-rate" }),
      clip({ kind: "analyzed-event" }),
    ];
    expect(clipKinds(clips).sort()).toEqual([
      "analyzed",
      "analyzed-event",
      "source-rate",
    ]);
    expect(clipKinds([])).toEqual([]);
  });

  it("orders the kinds by the names the page shows for them", () => {
    const clips = [
      clip({ kind: "timelapse" }),
      clip({ kind: "source-rate-event" }),
      clip({ kind: "analyzed-event" }),
      clip({ kind: "source-rate" }),
      clip({ kind: "analyzed" }),
    ];
    expect(clipKinds(clips)).toEqual([
      "analyzed",
      "source-rate",
      "analyzed-event",
      "source-rate-event",
      "timelapse",
    ]);
    expect(clipKinds(clips).map(clipKindName)).toEqual([
      "Analyzed frames",
      "Every frame",
      "Flagged moment, analyzed frames",
      "Flagged moment, every frame",
      "timelapse",
    ]);
  });
});

describe("filterClips", () => {
  const clips = [
    clip({ clipId: "a", kind: "analyzed", faceBlur: true }),
    clip({ clipId: "b", kind: "analyzed", faceBlur: false }),
    clip({ clipId: "c", kind: "source-rate", faceBlur: true }),
    clip({ clipId: "d", kind: "source-rate" }),
    clip({ clipId: "e", faceBlur: null }),
  ];
  const ids = (found: WorkflowClip[]): string[] =>
    found.map((item) => item.clipId);

  it("keeps every clip, in order, when both choices are open", () => {
    expect(ids(filterClips(clips, { kind: null, faces: null }))).toEqual([
      "a",
      "b",
      "c",
      "d",
      "e",
    ]);
  });

  it("narrows by kind", () => {
    expect(ids(filterClips(clips, { kind: "analyzed", faces: null }))).toEqual([
      "a",
      "b",
    ]);
  });

  it("narrows by each faces mark", () => {
    expect(ids(filterClips(clips, { kind: null, faces: "blurred" }))).toEqual([
      "a",
      "c",
    ]);
    expect(
      ids(filterClips(clips, { kind: null, faces: "not-blurred" })),
    ).toEqual(["b"]);
    expect(
      ids(filterClips(clips, { kind: null, faces: "not-stated" })),
    ).toEqual(["d", "e"]);
  });

  it("narrows by both", () => {
    expect(
      ids(filterClips(clips, { kind: "source-rate", faces: "blurred" })),
    ).toEqual(["c"]);
    expect(
      ids(filterClips(clips, { kind: "analyzed", faces: "not-stated" })),
    ).toEqual([]);
  });

  it("does not change the list it is given", () => {
    const before = ids(clips);
    filterClips(clips, { kind: "analyzed", faces: "blurred" });
    expect(ids(clips)).toEqual(before);
  });
});

describe("clipMatchesText (Requirement 8.4)", () => {
  const found = clip({
    title: "Conveyor loop, pass 23",
    kind: "source-rate-event",
    events: { count: 1, labels: ["Crawling"] },
  });

  it("matches every clip for an empty text", () => {
    expect(clipMatchesText(found, "")).toBe(true);
    expect(clipMatchesText(found, "   ")).toBe(true);
    expect(clipMatchesText(clip(), "")).toBe(true);
  });

  it("looks in the title, the clip id, the kind and the labels", () => {
    expect(clipMatchesText(found, "pass 23")).toBe(true);
    expect(clipMatchesText(found, "220510Z")).toBe(true);
    expect(clipMatchesText(found, "rate-event")).toBe(true);
    expect(clipMatchesText(found, "crawl")).toBe(true);
  });

  it("looks in the name the page shows for the kind", () => {
    expect(clipMatchesText(found, "flagged moment")).toBe(true);
    expect(clipMatchesText(found, "Every frame")).toBe(true);
    expect(clipMatchesText(found, "analyzed frames")).toBe(false);
    expect(clipMatchesText(clip({ kind: "timelapse" }), "timelapse")).toBe(
      true,
    );
  });

  it("ignores case and the space around the text", () => {
    expect(clipMatchesText(found, "CONVEYOR")).toBe(true);
    expect(clipMatchesText(found, "  crawling ")).toBe(true);
  });

  it("does not look anywhere else", () => {
    expect(clipMatchesText(found, "lying")).toBe(false);
    expect(clipMatchesText(found, "mp4")).toBe(false);
    expect(clipMatchesText(found, "abab")).toBe(false);
    expect(clipMatchesText(clip(), "source")).toBe(false);
  });

  it("does not look for the - that stands for a kind the record lacks", () => {
    expect(clipMatchesText(clip({ clipId: "plain" }), "-")).toBe(false);
    expect(clipMatchesText(clip({ clipId: "plain" }), "frame")).toBe(false);
  });
});

describe("the state of a clip's upload (Requirement 18.3)", () => {
  const upload = (
    state: string,
    reason?: string,
    uploadedAt: number | null = null,
  ): WorkflowClipUpload =>
    ({ state, reason, uploadedAt }) as unknown as WorkflowClipUpload;

  it("names each of the four states", () => {
    expect(
      uploadIndicator(upload("uploaded", undefined, 1797026790000)),
    ).toEqual({ type: "success", text: "Uploaded" });
    expect(uploadIndicator(upload("pending"))).toEqual({
      type: "pending",
      text: "Pending",
    });
    expect(uploadIndicator(upload("failed"))).toEqual({
      type: "error",
      text: "Failed",
    });
    expect(uploadIndicator(upload("skipped"))).toEqual({
      type: "stopped",
      text: "Skipped",
    });
  });

  it("shows a state it does not know as the device sent it", () => {
    expect(uploadIndicator(upload("archived"))).toEqual({
      type: "info",
      text: "archived",
    });
  });

  it("spells out the device's own reasons", () => {
    expect(uploadReasonText(upload("skipped", "too_old"))).toBe(
      "older than the upload window",
    );
    expect(uploadReasonText(upload("skipped", "face_blur"))).toBe(
      "not marked as blurred",
    );
    expect(uploadReasonText(upload("skipped", "kind"))).toBe(
      "its kind is not uploaded",
    );
    expect(uploadReasonText(upload("skipped", "too_large"))).toBe(
      "larger than the upload limit",
    );
    expect(uploadReasonText(upload("failed", "sha256_mismatch"))).toBe(
      "the file differs from its record",
    );
  });

  it("shows any other reason as the device recorded it", () => {
    expect(
      uploadReasonText(upload("pending", "AccessDenied (PutObject)")),
    ).toBe("AccessDenied (PutObject)");
    // Not a member of some prototype: a reason is looked up as a word.
    expect(uploadReasonText(upload("failed", "constructor"))).toBe(
      "constructor",
    );
    expect(uploadReasonText(upload("failed", "toString"))).toBe("toString");
  });

  it("has no reason text when the device gave none", () => {
    expect(uploadReasonText(upload("uploaded"))).toBe("");
    expect(
      uploadReasonText({ state: "pending", uploadedAt: null, reason: "" }),
    ).toBe("");
    expect(uploadReasonText(upload("failed", 7 as unknown as string))).toBe("");
  });

  it("knows whether the device says anything about uploads", () => {
    expect(clipsCarryUpload([])).toBe(false);
    expect(clipsCarryUpload([clip(), clip({ clipId: "b" })])).toBe(false);
    expect(
      clipsCarryUpload([
        clip(),
        clip({ clipId: "b", upload: { state: "pending", uploadedAt: null } }),
      ]),
    ).toBe(true);
  });
});
