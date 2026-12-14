/*
 * Unit tests for the Clips section of a deployed workflow's page
 * (deployed-workflow-clip-playback Requirements 8, 9, 10, 13.3 and 18.3).
 *
 * The device API is mocked at the module boundary: `listRegistrationClips`
 * is a jest.fn(), and `registrationClipMediaUrl` stays the real function, so
 * the addresses the tests read are the ones the page would use. `useAuth` is
 * mocked so the component runs without the auth context. jsdom does not play
 * media, so no test calls `play()`: the tests read the `video` element and
 * fire its `error` event.
 */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import format from "date-fns/format";

import * as RegistrationAPI from "api/WorkflowRegistrationAPI";
import type {
  WorkflowClip,
  WorkflowClipList,
} from "api/WorkflowRegistrationAPI";
import { LOCAL_SESSION_STORAGE_KEY } from "components/auth/localSession";
import { DATE_SECOND_WITHOUT_TZ } from "components/date-time-format";
import ClipsPanel, {
  CLIPS_PAGE_SIZE,
  CLIPS_POLL_INTERVAL_MS,
  CLIP_NOT_PLAYABLE_MESSAGE,
  CLIP_REMOVED_MESSAGE,
  clipsQueryKey,
} from "./ClipsPanel";

jest.mock("api/WorkflowRegistrationAPI", () => ({
  ...jest.requireActual("api/WorkflowRegistrationAPI"),
  listRegistrationClips: jest.fn(),
}));

// useAuth reads the auth context and cookies, which this harness does not
// provide. The tests switch the token sign-in on through this object.
const mockAuth = { token: "", authEnabled: false };
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): { token: string; authEnabled: boolean } => mockAuth,
}));

const REGISTRATION_ID = "wf-people:3";
const MEDIA_BASE =
  "http://localhost:5000/workflows/registrations/wf-people:3/clips";
const BASE_TS = 1797026710000;

function clip(
  clipId: string,
  overrides: Partial<WorkflowClip> = {},
): WorkflowClip {
  return {
    clipId,
    startTs: BASE_TS,
    endTs: BASE_TS + 5000,
    durationS: 5,
    file: { name: `${clipId}.mp4`, bytes: 1048576, sha256: "ab".repeat(32) },
    publishedAt: BASE_TS + 6000,
    ...overrides,
  };
}

function clipList(
  clips: WorkflowClip[],
  overrides: Partial<WorkflowClipList> = {},
): WorkflowClipList {
  return {
    workflowId: "wf-people",
    total: clips.length,
    clips,
    skipped: 0,
    storage: { limitBytes: 8 * 1024 ** 3, usedBytes: 3113851290 },
    ...overrides,
  };
}

const FULL = clip("20261211T220510Z_pass-023_source-rate", {
  startTs: BASE_TS + 30000,
  endTs: BASE_TS + 107377,
  durationS: 77.377,
  file: {
    name: "20261211T220510Z_pass-023_source-rate.mp4",
    bytes: 30180881,
    sha256: "cd".repeat(32),
    width: 1920,
    height: 1080,
    codec: "h264",
    fps: 59.94,
  },
  registrationId: "wf-people:3",
  kind: "source-rate",
  title: "Conveyor loop, pass 23",
  faceBlur: true,
  events: { count: 2, labels: ["crawling", "lying"] },
  attributes: [
    { label: "Speed unit", value: "px/s" },
    { label: "Scale", value: "assumed" },
  ],
  producer: { name: "example-producer", version: "0.2.0" },
});
const PLAIN = clip("plain-clip", { startTs: BASE_TS + 20000 });
const UNBLURRED = clip("analyzed-clip", {
  startTs: BASE_TS + 10000,
  durationS: 12.5,
  kind: "analyzed",
  faceBlur: false,
  registrationId: "wf-people:2",
  events: { count: 0 },
  file: { name: "analyzed-clip.mp4", bytes: 438000, sha256: "ef".repeat(32) },
});

const listMock = RegistrationAPI.listRegistrationClips as jest.Mock;
let queryClient: QueryClient;

function renderPanel(): void {
  queryClient = new QueryClient({
    // No garbage-collection timers outlive a test.
    defaultOptions: { queries: { retry: false, cacheTime: Infinity } },
    logger: {
      log: () => undefined,
      warn: () => undefined,
      error: () => undefined,
    },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <ClipsPanel registrationId={REGISTRATION_ID} />
    </QueryClientProvider>,
  );
}

/**
 * Ask the device again, as the 10 s poll does. react-query tells React of
 * the answer in a task of its own, so that task is waited for as well.
 */
async function refresh(): Promise<void> {
  await act(async () => {
    await queryClient.refetchQueries();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function table(): NonNullable<
  ReturnType<ReturnType<typeof createWrapper>["findTable"]>
> {
  const found = createWrapper(document.body).findTable();
  if (!found) {
    throw new Error("the Clips table is not rendered");
  }
  return found;
}

/** The texts of the column headers, the selection column first. */
function headerTexts(): string[] {
  return within(table().getElement())
    .getAllByRole("columnheader")
    .map((header) => (header.textContent ?? "").trim());
}

/** The cells of each row of the table, by column header. */
function rows(): Record<string, string>[] {
  const headers = headerTexts();
  return table()
    .findRows()
    .map((row) => {
      const cells = within(row.getElement()).getAllByRole("cell");
      const byHeader: Record<string, string> = {};
      cells.forEach((cell, index) => {
        const header = headers[index].replace(/ \(UTC.*\)$/, "");
        byHeader[header] = (cell.textContent ?? "").trim();
      });
      return byHeader;
    });
}

function clipColumn(): string[] {
  return rows().map((row) => row.Clip);
}

function choose(label: string): void {
  const row = table()
    .findRows()
    .find((candidate) => within(candidate.getElement()).queryByText(label));
  if (!row) {
    throw new Error(`no row for ${label}`);
  }
  fireEvent.click(within(row.getElement()).getByText(label));
}

function videos(): HTMLVideoElement[] {
  return screen.queryAllByTestId("clip-video") as HTMLVideoElement[];
}

function select(testId: string, value: string): void {
  const wrapper = createWrapper(document.body).findSelect(
    `[data-testid="${testId}"]`,
  );
  if (!wrapper) {
    throw new Error(`no select ${testId}`);
  }
  wrapper.openDropdown();
  wrapper.selectOptionByValue(value);
}

/** The text of the section: its heading, counter and description first. */
function heading(): string {
  return screen.getByTestId("clips-section").textContent ?? "";
}

/** The text of the player: each detail reads "<label><value>". */
function playerText(): string {
  return screen.getByTestId("clip-player").textContent ?? "";
}

beforeEach(() => {
  mockAuth.token = "";
  mockAuth.authEnabled = false;
  window.sessionStorage.clear();
});

afterEach(() => {
  jest.useRealTimers();
});

describe("ClipsPanel: when the section shows (Requirement 8.1)", () => {
  it("renders nothing before the first answer", () => {
    listMock.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.queryByTestId("clips-section")).toBeNull();
    expect(document.body.textContent).toBe("");
  });

  it("renders nothing for a workflow without a clip", async () => {
    listMock.mockResolvedValue(clipList([]));
    renderPanel();
    await refresh();
    expect(listMock).toHaveBeenCalledWith(REGISTRATION_ID);
    expect(screen.queryByTestId("clips-section")).toBeNull();
    expect(document.body.textContent).toBe("");
  });

  it("renders nothing when the request fails, as on a device without clip playback", async () => {
    listMock.mockRejectedValue(new Error("Request failed with status 404"));
    renderPanel();
    await refresh();
    expect(screen.queryByTestId("clips-section")).toBeNull();
  });

  it("renders nothing when the client function is not there or answers nothing", async () => {
    listMock.mockResolvedValue(undefined);
    renderPanel();
    await refresh();
    expect(screen.queryByTestId("clips-section")).toBeNull();
  });

  it("shows the section once the workflow has a clip", async () => {
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    expect(await screen.findByTestId("clips-section")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /Clips/ })).toBeInTheDocument();
    expect(videos()).toHaveLength(0);
  });

  it("keeps the last answer when a refresh fails", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    listMock.mockRejectedValue(new Error("Network Error"));
    await refresh();
    expect(listMock).toHaveBeenCalledTimes(2);
    expect(clipColumn()).toEqual(["Conveyor loop, pass 23", "plain-clip"]);
  });

  it("goes when the last clip is gone and none is open", async () => {
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    listMock.mockResolvedValue(clipList([]));
    await refresh();
    expect(screen.queryByTestId("clips-section")).toBeNull();
  });
});

describe("ClipsPanel: the list (Requirements 8.2 to 8.7, 10.2, 10.3)", () => {
  it("shows every column, with - for what a record does not have", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    const [full, plain, unblurred] = rows();

    expect(full.Started).toBe(format(FULL.startTs, DATE_SECOND_WITHOUT_TZ));
    expect(full.Clip).toBe("Conveyor loop, pass 23");
    expect(full.Kind).toBe("Every frame");
    expect(full.Length).toBe("1:17");
    expect(full.Flagged).toBe("2 (crawling, lying)");
    expect(full.Faces).toBe("Blurred");
    expect(full.Version).toBe("3");
    expect(full.Size).toBe("28.8 MB");
    expect(full.Actions).toBe("Download");

    expect(plain.Clip).toBe("plain-clip");
    expect(plain.Kind).toBe("-");
    expect(plain.Length).toBe("0:05");
    expect(plain.Flagged).toBe("-");
    expect(plain.Faces).toBe("Not stated");
    expect(plain.Version).toBe("-");
    expect(plain.Size).toBe("1.0 MB");

    expect(unblurred.Kind).toBe("Analyzed frames");
    expect(unblurred.Flagged).toBe("0");
    expect(unblurred.Faces).toBe("Not blurred");
    expect(unblurred.Version).toBe("2");
    expect(unblurred.Size).toBe("428 KB");

    expect(Object.keys(full)).toEqual([
      "Clip to play",
      "Started",
      "Clip",
      "Kind",
      "Length",
      "Flagged",
      "Faces",
      "Version",
      "Size",
      "Actions",
    ]);
  });

  it("names each kind it knows in words, and lists a clip of any other kind with the kind of its record (Requirement 8.8)", async () => {
    const kinds = [
      "source-rate",
      "analyzed",
      "source-rate-event",
      "analyzed-event",
      "timelapse",
    ];
    listMock.mockResolvedValue(
      clipList(
        kinds.map((kind, index) =>
          clip(`clip-of-${kind}`, { kind, startTs: BASE_TS - index * 1000 }),
        ),
      ),
    );
    renderPanel();
    await screen.findByTestId("clips-section");

    expect(heading()).toContain("(5)");
    expect(rows().map((row) => [row.Clip, row.Kind])).toEqual([
      ["clip-of-source-rate", "Every frame"],
      ["clip-of-analyzed", "Analyzed frames"],
      ["clip-of-source-rate-event", "Flagged moment, every frame"],
      ["clip-of-analyzed-event", "Flagged moment, analyzed frames"],
      ["clip-of-timelapse", "timelapse"],
    ]);

    // The row of the kind it has no name for is a row like any other.
    choose("clip-of-timelapse");
    expect(videos()).toHaveLength(1);
    expect(videos()[0].getAttribute("src")).toBe(
      `${MEDIA_BASE}/clip-of-timelapse/media`,
    );
    expect(playerText()).toContain("Kindtimelapse");
  });

  it("names the time zone of the Started column", async () => {
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    const header = headerTexts().find((text) => text.includes("Started"));
    expect(header).toMatch(/Started \(UTC[+-]\d\d:\d\d\)/);
  });

  it("counts the clips and states the bound, the usage and what Faces means", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    const text = heading();
    expect(text).toContain("(3)");
    expect(text).toContain("Clips published for this workflow on this device.");
    expect(text).toContain(
      "The device keeps up to 8.0 GB of clips for all workflows and removes the oldest first (2.9 GB in use).",
    );
    expect(text).toContain(
      "Faces shows what a clip's producer recorded. The pictures of this workflow's runs are not blurred.",
    );
    expect(text).not.toContain("are listed");
  });

  it("leaves the usage out before the device has counted it", async () => {
    listMock.mockResolvedValue(
      clipList([PLAIN], {
        storage: { limitBytes: 67108864, usedBytes: null },
      }),
    );
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(heading()).toContain(
      "The device keeps up to 64.0 MB of clips for all workflows and removes the oldest first.",
    );
    expect(heading()).not.toContain("in use");
  });

  it("still says that the oldest clips go first when the device sends no bound", async () => {
    listMock.mockResolvedValue(clipList([PLAIN], { storage: null }));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(heading()).toContain(
      "The device keeps the clips of all workflows within a bound and removes the oldest first.",
    );
  });

  it("states both numbers when the folder holds more clips than were returned", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN], { total: 2150 }));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(heading()).toContain("The newest 2 of 2150 clips are listed.");
  });

  it("shows the newest clip first, whatever order the answer has", async () => {
    listMock.mockResolvedValue(clipList([UNBLURRED, FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(clipColumn()).toEqual([
      "Conveyor loop, pass 23",
      "plain-clip",
      "analyzed-clip",
    ]);
  });

  it("sorts by Started, Length and Size", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    const headers = headerTexts();
    const column = (name: string): number =>
      headers.findIndex((header) => header.startsWith(name)) + 1;

    table().findColumnSortingArea(column("Length"))?.click();
    expect(rows().map((row) => row.Length)).toEqual(["0:05", "0:12", "1:17"]);
    table().findColumnSortingArea(column("Size"))?.click();
    expect(rows().map((row) => row.Size)).toEqual([
      "428 KB",
      "1.0 MB",
      "28.8 MB",
    ]);
    table().findColumnSortingArea(column("Started"))?.click();
    expect(clipColumn()).toEqual([
      "analyzed-clip",
      "plain-clip",
      "Conveyor loop, pass 23",
    ]);
    // The other columns do not sort.
    for (const name of ["Clip", "Kind", "Flagged", "Faces", "Version"]) {
      expect(table().findColumnSortingArea(column(name))).toBeNull();
    }
  });

  it("shows ten clips a page", async () => {
    const many = Array.from({ length: 23 }, (_unused, index) =>
      clip(`clip-${String(index).padStart(2, "0")}`, {
        startTs: BASE_TS + index * 1000,
      }),
    );
    listMock.mockResolvedValue(clipList(many));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(CLIPS_PAGE_SIZE).toBe(10);
    expect(heading()).toContain("(23)");
    expect(clipColumn()).toEqual(
      many
        .slice(13)
        .reverse()
        .map((item) => item.clipId),
    );
    table().findPagination()?.findNextPageButton().click();
    expect(clipColumn()).toHaveLength(10);
    expect(clipColumn()[0]).toBe("clip-12");
    table().findPagination()?.findNextPageButton().click();
    expect(clipColumn()).toEqual(["clip-02", "clip-01", "clip-00"]);
  });

  it("filters by text over the title, the clip id, the kind and the labels", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    const input = table().findTextFilter()?.findInput();

    input?.setInputValue("conveyor");
    expect(clipColumn()).toEqual(["Conveyor loop, pass 23"]);
    expect(heading()).toContain("(1/3)");
    input?.setInputValue("LYING");
    expect(clipColumn()).toEqual(["Conveyor loop, pass 23"]);
    input?.setInputValue("analyzed");
    expect(clipColumn()).toEqual(["analyzed-clip"]);
    // The kind as the column shows it, and as the record has it.
    input?.setInputValue("every frame");
    expect(clipColumn()).toEqual(["Conveyor loop, pass 23"]);
    input?.setInputValue("source-rate");
    expect(clipColumn()).toEqual(["Conveyor loop, pass 23"]);
    input?.setInputValue("plain-");
    expect(clipColumn()).toEqual(["plain-clip"]);
    input?.setInputValue("");
    expect(clipColumn()).toHaveLength(3);
    expect(heading()).toContain("(3)");
  });

  it("filters by one kind among those present", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    const kinds = createWrapper(document.body).findSelect(
      '[data-testid="clips-kind-filter"]',
    );
    kinds?.openDropdown();
    expect(
      kinds
        ?.findDropdown()
        .findOptions()
        .map((option) => option.getElement().textContent),
    ).toEqual(["Any kind", "Analyzed frames", "Every frame"]);

    kinds?.selectOptionByValue("analyzed");
    expect(clipColumn()).toEqual(["analyzed-clip"]);
    expect(heading()).toContain("(1/3)");
    expect(kinds?.findTrigger().getElement().textContent).toBe(
      "Analyzed frames",
    );
    select("clips-kind-filter", "");
    expect(clipColumn()).toHaveLength(3);
    expect(heading()).toContain("(3)");
  });

  it("offers a kind it has no name for with the kind of the record", async () => {
    listMock.mockResolvedValue(
      clipList([
        FULL,
        UNBLURRED,
        clip("timelapse-clip", { kind: "timelapse", startTs: BASE_TS }),
      ]),
    );
    renderPanel();
    await screen.findByTestId("clips-section");
    const kinds = createWrapper(document.body).findSelect(
      '[data-testid="clips-kind-filter"]',
    );
    kinds?.openDropdown();
    expect(
      kinds
        ?.findDropdown()
        .findOptions()
        .map((option) => option.getElement().textContent),
    ).toEqual(["Any kind", "Analyzed frames", "Every frame", "timelapse"]);

    kinds?.selectOptionByValue("timelapse");
    expect(clipColumn()).toEqual(["timelapse-clip"]);
    expect(heading()).toContain("(1/3)");
  });

  it("filters by each of the three faces marks", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");

    select("clips-faces-filter", "blurred");
    expect(clipColumn()).toEqual(["Conveyor loop, pass 23"]);
    select("clips-faces-filter", "not-blurred");
    expect(clipColumn()).toEqual(["analyzed-clip"]);
    select("clips-faces-filter", "not-stated");
    expect(clipColumn()).toEqual(["plain-clip"]);
    expect(heading()).toContain("(1/3)");
    select("clips-faces-filter", "");
    expect(clipColumn()).toHaveLength(3);
  });

  it("says so when no clip matches the filter", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    select("clips-kind-filter", "analyzed");
    select("clips-faces-filter", "blurred");
    expect(table().findRows()).toHaveLength(0);
    expect(table().findEmptySlot()?.getElement().textContent).toContain(
      "No clips match",
    );
    expect(heading()).toContain("(0/3)");

    select("clips-faces-filter", "");
    table().findTextFilter()?.findInput().setInputValue("no such clip");
    expect(table().findEmptySlot()?.getElement().textContent).toContain(
      "No clips match",
    );
  });

  it("renders the strings of a record as text", async () => {
    const hostile = clip("hostile", {
      title: '<img src=x onerror="alert(1)">',
      events: { count: 1, labels: ["<script>alert(2)</script>"] },
      attributes: [{ label: "<b>bold</b>", value: "<i>italic</i>" }],
    });
    listMock.mockResolvedValue(clipList([hostile]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose('<img src=x onerror="alert(1)">');
    const section = within(screen.getByTestId("clips-section"));
    // Each string is found as the text of an element, so none of them
    // became markup: a parsed tag would have no such text.
    expect(
      section.getAllByText('<img src=x onerror="alert(1)">').length,
    ).toBeGreaterThan(0);
    expect(
      section.getAllByText("1 (<script>alert(2)</script>)").length,
    ).toBeGreaterThan(0);
    expect(section.getByText("<b>bold</b>")).toBeInTheDocument();
    expect(section.getByText("<i>italic</i>")).toBeInTheDocument();
    expect(section.queryByRole("img")).toBeNull();
    expect(section.queryByText("bold")).toBeNull();
    expect(section.queryByText("italic")).toBeNull();
  });
});

describe("ClipsPanel: the Cloud column (Requirement 18.3)", () => {
  const UPLOADED = clip("uploaded-clip", {
    startTs: BASE_TS + 50000,
    upload: { state: "uploaded", uploadedAt: BASE_TS + 60000 },
  });
  const WAITING = clip("waiting-clip", {
    startTs: BASE_TS + 40000,
    upload: { state: "pending", uploadedAt: null },
  });
  const RETRYING = clip("retrying-clip", {
    startTs: BASE_TS + 30000,
    upload: {
      state: "pending",
      reason: "AccessDenied (PutObject)",
      uploadedAt: null,
    },
  });
  const FAILED = clip("failed-clip", {
    startTs: BASE_TS + 20000,
    upload: { state: "failed", reason: "sha256_mismatch", uploadedAt: null },
  });
  const SKIPPED = clip("skipped-clip", {
    startTs: BASE_TS + 10000,
    faceBlur: false,
    upload: { state: "skipped", reason: "face_blur", uploadedAt: null },
  });

  it("is not there while the device says nothing about uploads", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN, UNBLURRED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(headerTexts()).not.toContain("Cloud");
    expect(heading()).not.toContain("Cloud");
  });

  it("shows the state of every clip, with the reason when there is one", async () => {
    listMock.mockResolvedValue(
      clipList([UPLOADED, WAITING, RETRYING, FAILED, SKIPPED]),
    );
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(rows().map((row) => [row.Clip, row.Cloud])).toEqual([
      ["uploaded-clip", "Uploaded"],
      ["waiting-clip", "Pending"],
      ["retrying-clip", "PendingAccessDenied (PutObject)"],
      ["failed-clip", "Failedthe file differs from its record"],
      ["skipped-clip", "Skippednot marked as blurred"],
    ]);
  });

  it("stands beside Faces", async () => {
    listMock.mockResolvedValue(clipList([UPLOADED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(Object.keys(rows()[0])).toEqual([
      "Clip to play",
      "Started",
      "Clip",
      "Kind",
      "Length",
      "Flagged",
      "Faces",
      "Cloud",
      "Version",
      "Size",
      "Actions",
    ]);
  });

  it("shows - for a clip the device says nothing about", async () => {
    listMock.mockResolvedValue(clipList([UPLOADED, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(rows().map((row) => row.Cloud)).toEqual(["Uploaded", "-"]);
  });

  it("says what the column means", async () => {
    listMock.mockResolvedValue(clipList([UPLOADED]));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(heading()).toContain(
      "Cloud shows whether this device uploaded a clip.",
    );
  });

  it("comes and goes with the device's answer, without a reload", async () => {
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(headerTexts()).not.toContain("Cloud");
    listMock.mockResolvedValue(
      clipList([{ ...PLAIN, upload: { state: "pending", uploadedAt: null } }]),
    );
    await refresh();
    expect(headerTexts()).toContain("Cloud");
    expect(rows()[0].Cloud).toBe("Pending");
    listMock.mockResolvedValue(clipList([PLAIN]));
    await refresh();
    expect(headerTexts()).not.toContain("Cloud");
  });

  it("is in the details of the clip that plays", async () => {
    listMock.mockResolvedValue(clipList([SKIPPED, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("skipped-clip");
    expect(playerText()).toContain("CloudSkippednot marked as blurred");
    choose("plain-clip");
    expect(playerText()).not.toContain("Cloud");
  });

  it("renders a reason as text", async () => {
    const markup = clip("markup-clip", {
      upload: {
        state: "failed",
        reason: '<img src=x onerror="alert(1)">',
        uploadedAt: null,
      },
    });
    listMock.mockResolvedValue(clipList([markup]));
    renderPanel();
    await screen.findByTestId("clips-section");
    expect(rows()[0].Cloud).toBe('Failed<img src=x onerror="alert(1)">');
    const section = within(screen.getByTestId("clips-section"));
    expect(
      section.getByText('<img src=x onerror="alert(1)">'),
    ).toBeInTheDocument();
    expect(section.queryByRole("img")).toBeNull();
  });
});

describe("ClipsPanel: the player (Requirement 9)", () => {
  it("plays the chosen clip in one video element with the browser's controls", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("Conveyor loop, pass 23");

    const [video] = videos();
    expect(videos()).toHaveLength(1);
    expect(video.getAttribute("src")).toBe(
      `${MEDIA_BASE}/20261211T220510Z_pass-023_source-rate/media`,
    );
    expect(video.controls).toBe(true);
    // Started by the component when the metadata is there (the next test),
    // not by the autoplay attribute.
    expect(video.autoplay).toBe(false);
    expect(video.muted).toBe(true);
    expect(video.getAttribute("preload")).toBe("metadata");
    // The box has the record's picture shape before the file is read.
    expect(video.style.aspectRatio).toBe("auto 1920 / 1080");
    expect(video.getAttribute("aria-label")).toBe(
      "Clip Conveyor loop, pass 23",
    );
    // The player sits above the table.
    const player = screen.getByTestId("clip-player");
    expect(
      player.compareDocumentPosition(table().getElement()) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("starts the clip when its metadata is there, and leaves a refusal to the browser's play control", async () => {
    // jsdom plays no media: play is replaced for this test.
    const original = HTMLMediaElement.prototype.play;
    const play = jest.fn<Promise<void>, []>().mockResolvedValue(undefined);
    HTMLMediaElement.prototype.play = play;
    try {
      listMock.mockResolvedValue(clipList([FULL, PLAIN]));
      renderPanel();
      await screen.findByTestId("clips-section");
      choose("plain-clip");
      expect(play).not.toHaveBeenCalled();
      fireEvent.loadedMetadata(videos()[0]);
      expect(play).toHaveBeenCalledTimes(1);
      expect(play.mock.instances[0]).toBe(videos()[0]);
      // A browser that does not let a clip start by itself rejects: the
      // player stays as it is, with the browser's controls.
      play.mockRejectedValue(new Error("NotAllowedError"));
      choose("Conveyor loop, pass 23");
      fireEvent.loadedMetadata(videos()[0]);
      await act(async () => {
        await Promise.resolve();
      });
      expect(play).toHaveBeenCalledTimes(2);
      expect(videos()).toHaveLength(1);
      expect(screen.getByTestId("clip-player").textContent).not.toContain(
        CLIP_NOT_PLAYABLE_MESSAGE,
      );
    } finally {
      HTMLMediaElement.prototype.play = original;
    }
  });

  it("shows the details of the clip", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("Conveyor loop, pass 23");
    const text = playerText();
    expect(text).toMatch(/Started \(UTC[+-]\d\d:\d\d\)/);
    expect(text).toContain(format(FULL.startTs, DATE_SECOND_WITHOUT_TZ));
    for (const detail of [
      "Length1:17",
      "KindEvery frame",
      "FacesBlurred",
      "Version3",
      "Picture1920 x 1080, h264, 59.94 fps",
      "Size28.8 MB",
      "Flagged2 (crawling, lying)",
      "Producerexample-producer 0.2.0",
      "Speed unitpx/s",
      "Scaleassumed",
    ]) {
      expect(text).toContain(detail);
    }
  });

  it("shows - in the details for what the record does not have", async () => {
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    const text = playerText();
    for (const detail of [
      "Length0:05",
      "Kind-",
      "FacesNot stated",
      "Version-",
      "Picture-",
      "Size1.0 MB",
      "Flagged-",
      "Producer-",
    ]) {
      expect(text).toContain(detail);
    }
  });

  it("carries no token in the address while sign-in is off", async () => {
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    expect(videos()[0].getAttribute("src")).toBe(
      `${MEDIA_BASE}/plain-clip/media`,
    );
  });

  it("carries the token of the token sign-in while it is on", async () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "bearer token/with+signs";
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    expect(videos()[0].getAttribute("src")).toBe(
      `${MEDIA_BASE}/plain-clip/media?token=bearer+token%2Fwith%2Bsigns`,
    );
  });

  it("carries the session token of the local login while that is on", async () => {
    window.sessionStorage.setItem(
      LOCAL_SESSION_STORAGE_KEY,
      JSON.stringify({
        token: "payload.signature",
        expiresAt: Math.floor(Date.now() / 1000) + 3600,
        role: "Operator",
        username: "operator1",
      }),
    );
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    expect(videos()[0].getAttribute("src")).toBe(
      `${MEDIA_BASE}/plain-clip/media?token=payload.signature`,
    );
  });

  it("does not use a token it was given while the token sign-in is off", async () => {
    mockAuth.authEnabled = false;
    mockAuth.token = "left-over";
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    expect(videos()[0].getAttribute("src")).not.toContain("token");
  });

  it("loads another clip into the same place when another row is chosen", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("Conveyor loop, pass 23");
    const first = videos()[0];
    choose("plain-clip");
    expect(videos()).toHaveLength(1);
    expect(videos()[0]).not.toBe(first);
    expect(videos()[0].getAttribute("src")).toBe(
      `${MEDIA_BASE}/plain-clip/media`,
    );
    // A record without a picture size: 16:9 until the file says otherwise.
    expect(videos()[0].style.aspectRatio).toBe("auto 16 / 9");
    expect(
      within(screen.getByTestId("clip-player")).getByRole("heading", {
        name: "plain-clip",
      }),
    ).toBeInTheDocument();
  });

  it("brings the picture into view when a clip is chosen, and not on a refresh", async () => {
    // jsdom has no scrollIntoView.
    const scrollIntoView = jest.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    try {
      listMock.mockResolvedValue(clipList([FULL, PLAIN]));
      renderPanel();
      await screen.findByTestId("clips-section");
      expect(scrollIntoView).not.toHaveBeenCalled();
      choose("plain-clip");
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      expect(scrollIntoView).toHaveBeenLastCalledWith({ block: "nearest" });
      expect(scrollIntoView.mock.instances[0]).toBe(videos()[0]);
      await refresh();
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      choose("Conveyor loop, pass 23");
      expect(scrollIntoView).toHaveBeenCalledTimes(2);
      expect(scrollIntoView.mock.instances[1]).toBe(videos()[0]);
      // The message for an error has no picture; choosing again has one.
      fireEvent.error(videos()[0]);
      expect(scrollIntoView).toHaveBeenCalledTimes(2);
      choose("Conveyor loop, pass 23");
      expect(scrollIntoView).toHaveBeenCalledTimes(3);
      expect(scrollIntoView.mock.instances[2]).toBe(videos()[0]);
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("marks the row of the clip that is playing", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    const radios = screen.getAllByRole("radio") as HTMLInputElement[];
    expect(radios.map((radio) => radio.checked)).toEqual([false, true]);
    // Choosing through the row's own control works as well.
    table().findRowSelectionArea(1)?.click();
    expect(videos()[0].getAttribute("src")).toContain(
      "20261211T220510Z_pass-023_source-rate",
    );
  });

  it("removes the video element when the player is closed", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    expect(videos()).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Close the player" }));
    expect(videos()).toHaveLength(0);
    expect(screen.queryByTestId("clip-player")).toBeNull();
    expect(clipColumn()).toHaveLength(2);
  });

  it("offers a download of the clip in every row and in the player", async () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "secret";
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    const rowLinks = table()
      .findRows()
      .map((row) =>
        within(row.getElement()).getByRole("link").getAttribute("href"),
      );
    expect(rowLinks).toEqual([
      `${MEDIA_BASE}/20261211T220510Z_pass-023_source-rate/media?download=true&token=secret`,
      `${MEDIA_BASE}/plain-clip/media?download=true&token=secret`,
    ]);

    // A click on a row's link does not choose the row.
    const link = within(table().findRows()[1].getElement()).getByRole("link");
    link.addEventListener("click", (event) => event.preventDefault());
    fireEvent.click(link);
    expect(videos()).toHaveLength(0);

    choose("plain-clip");
    const download = within(screen.getByTestId("clip-player")).getByRole(
      "link",
      { name: "Download clip plain-clip" },
    );
    expect(download.getAttribute("href")).toBe(
      `${MEDIA_BASE}/plain-clip/media?download=true&token=secret`,
    );
  });

  it("says that the clip cannot be played when the video element reports an error", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    fireEvent.error(videos()[0]);

    const player = screen.getByTestId("clip-player");
    expect(player.textContent).toContain(CLIP_NOT_PLAYABLE_MESSAGE);
    expect(player.textContent).not.toContain(CLIP_REMOVED_MESSAGE);
    // The message takes the place of the picture, and the download stays.
    expect(videos()).toHaveLength(0);
    expect(
      within(player).getByRole("link", { name: "Download clip plain-clip" }),
    ).toBeInTheDocument();

    // Choosing the clip again tries again.
    choose("plain-clip");
    expect(videos()).toHaveLength(1);
    expect(screen.getByTestId("clip-player").textContent).not.toContain(
      CLIP_NOT_PLAYABLE_MESSAGE,
    );
  });

  it("says that the clip was removed when it is no longer in the list", async () => {
    listMock.mockResolvedValue(clipList([FULL, PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    listMock.mockResolvedValue(clipList([FULL]));
    await refresh();

    // The player keeps the clip and its details until it is closed.
    expect(videos()).toHaveLength(1);
    expect(clipColumn()).toEqual(["Conveyor loop, pass 23"]);
    fireEvent.error(videos()[0]);
    const player = screen.getByTestId("clip-player");
    expect(player.textContent).toContain(CLIP_REMOVED_MESSAGE);
    expect(player.textContent).not.toContain(CLIP_NOT_PLAYABLE_MESSAGE);
    expect(player.textContent).toContain("plain-clip");
    expect(
      within(player).getByRole("link", { name: "Download clip plain-clip" }),
    ).toBeInTheDocument();
  });

  it("keeps the section while a clip is open although the list is empty", async () => {
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await screen.findByTestId("clips-section");
    choose("plain-clip");
    listMock.mockResolvedValue(clipList([]));
    await refresh();
    expect(screen.getByTestId("clips-section")).toBeInTheDocument();
    expect(videos()).toHaveLength(1);
    expect(table().findEmptySlot()?.getElement().textContent).toContain(
      "No clips",
    );
    fireEvent.click(screen.getByRole("button", { name: "Close the player" }));
    expect(screen.queryByTestId("clips-section")).toBeNull();
  });
});

describe("ClipsPanel: refreshing (Requirement 8.5)", () => {
  // Flush pending microtasks (mock promise resolutions and react-query state
  // updates) without waitFor, which does not cooperate with fake timers.
  async function flushMicrotasks(times = 5): Promise<void> {
    for (let i = 0; i < times; i += 1) {
      // eslint-disable-next-line no-await-in-loop
      await act(async () => {
        await Promise.resolve();
      });
    }
  }

  it("asks the device again every 10 s", async () => {
    jest.useFakeTimers();
    listMock.mockResolvedValue(clipList([PLAIN]));
    renderPanel();
    await flushMicrotasks();
    expect(CLIPS_POLL_INTERVAL_MS).toBe(10000);
    expect(clipsQueryKey(REGISTRATION_ID)).toEqual([
      "listRegistrationClips",
      REGISTRATION_ID,
    ]);
    expect(listMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      jest.advanceTimersByTime(CLIPS_POLL_INTERVAL_MS - 100);
      await Promise.resolve();
    });
    await flushMicrotasks(2);
    expect(listMock).toHaveBeenCalledTimes(1);
    for (let poll = 2; poll <= 4; poll += 1) {
      // eslint-disable-next-line no-await-in-loop
      await act(async () => {
        jest.advanceTimersByTime(CLIPS_POLL_INTERVAL_MS);
        await Promise.resolve();
      });
      // eslint-disable-next-line no-await-in-loop
      await flushMicrotasks(2);
      expect(listMock).toHaveBeenCalledTimes(poll);
    }
  });

  it("keeps asking while the workflow has no clip, so a first clip appears", async () => {
    jest.useFakeTimers();
    listMock.mockResolvedValue(clipList([]));
    renderPanel();
    await flushMicrotasks();
    expect(screen.queryByTestId("clips-section")).toBeNull();
    listMock.mockResolvedValue(clipList([PLAIN]));
    await act(async () => {
      jest.advanceTimersByTime(CLIPS_POLL_INTERVAL_MS);
      await Promise.resolve();
    });
    await flushMicrotasks();
    // react-query tells React of the answer in a task of its own.
    await act(async () => {
      jest.advanceTimersByTime(10);
      await Promise.resolve();
    });
    await flushMicrotasks();
    expect(listMock).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("clips-section")).toBeInTheDocument();
    expect(clipColumn()).toEqual(["plain-clip"]);
  });

  it("adds a new clip without changing the filter, the sorting, the page or the clip that plays", async () => {
    const many = Array.from({ length: 12 }, (_unused, index) =>
      clip(`clip-${String(index).padStart(2, "0")}`, {
        startTs: BASE_TS + index * 1000,
        durationS: 20 - index,
        kind: index % 2 ? "analyzed" : "source-rate",
      }),
    );
    listMock.mockResolvedValue(clipList(many));
    renderPanel();
    await screen.findByTestId("clips-section");

    table().findTextFilter()?.findInput().setInputValue("clip-");
    table()
      .findColumnSortingArea(headerTexts().indexOf("Length") + 1)
      ?.click();
    table().findPagination()?.findNextPageButton().click();
    expect(clipColumn()).toEqual(["clip-01", "clip-00"]);
    choose("clip-01");
    const video = videos()[0];

    const newer = clip("clip-12", { startTs: BASE_TS + 12000, durationS: 8 });
    listMock.mockResolvedValue(clipList([newer, ...many]));
    await refresh();

    expect(heading()).toContain("(13/13)");
    expect(
      table().findTextFilter()?.findInput().findNativeInput().getElement()
        .value,
    ).toBe("clip-");
    expect(
      table().findPagination()?.findCurrentPage().getElement().textContent,
    ).toBe("2");
    // Still sorted by length, ascending: the two longest are on page 2.
    expect(clipColumn()).toEqual(["clip-02", "clip-01", "clip-00"]);
    expect(videos()).toHaveLength(1);
    expect(videos()[0]).toBe(video);
  });
});
