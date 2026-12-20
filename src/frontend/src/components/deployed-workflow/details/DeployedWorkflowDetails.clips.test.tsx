/*
 * The Clips section on the deployed workflow's page
 * (deployed-workflow-clip-playback Requirement 8.1): it sits between the
 * continuous status panel and the Executions table while the workflow has a
 * clip, and the page is as it was while it has none.
 *
 * The API is mocked at the module boundary, as in the page's other tests.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import * as RegistrationAPI from "api/WorkflowRegistrationAPI";
import type {
  ContinuousStatus,
  WorkflowClip,
  WorkflowClipList,
  WorkflowRegistrationDetails,
} from "api/WorkflowRegistrationAPI";
import { AppLayoutContext } from "components/layout/AppLayoutContext";
import DeployedWorkflowDetails from "./DeployedWorkflowDetails";

jest.mock("api/WorkflowRegistrationAPI");
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): { token: string; authEnabled: boolean } => ({
    token: "",
    authEnabled: false,
  }),
}));

const REGISTRATION_ID = "wf-people:3";

const DETAILS: WorkflowRegistrationDetails = {
  registrationId: REGISTRATION_ID,
  workflowId: "wf-people",
  name: "Clip demo",
  version: "3",
  arch: "arm64",
  artifactPath: "/greengrass/artifacts/wf-people/3",
  status: "registered",
  registeredAt: 1700000000,
  executions: [],
};

const CONTINUOUS: ContinuousStatus = {
  registrationId: REGISTRATION_ID,
  state: "paused",
  configuredFps: 2,
  effectiveFps: 0,
  counters: {
    started: 10,
    completed: 10,
    failed: 0,
    skippedBusy: 0,
    skippedNoNewFrame: 0,
    notable: 0,
    outputsSent: 0,
    streamUnavailable: 0,
  },
  streamHealth: { state: "streaming" },
  pausedAtMs: 1700000100000,
  cameraSourceId: "cfg-7",
  runInProgress: false,
};

const CLIP: WorkflowClip = {
  clipId: "clip-1",
  startTs: 1797026710000,
  endTs: 1797026715000,
  durationS: 5,
  file: { name: "clip-1.mp4", bytes: 1048576, sha256: "ab".repeat(32) },
  faceBlur: true,
  publishedAt: 1797026716000,
};

function clipList(clips: WorkflowClip[]): WorkflowClipList {
  return {
    workflowId: "wf-people",
    total: clips.length,
    clips,
    skipped: 0,
    storage: { limitBytes: 8 * 1024 ** 3, usedBytes: null },
  };
}

function renderDetails(): void {
  const queryClient = new QueryClient({
    // No garbage-collection timers outlive a test.
    defaultOptions: {
      queries: { retry: false, cacheTime: Infinity },
      mutations: { retry: false, cacheTime: Infinity },
    },
    logger: {
      log: () => undefined,
      warn: () => undefined,
      error: () => undefined,
    },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/deployed-workflows/${REGISTRATION_ID}`]}>
        <AppLayoutContext.Provider
          value={{
            openNavigation: false,
            setOpenNavigation: jest.fn(),
            notifications: [],
            tablesInfo: {},
            tablesPref: {},
            setTableInfo: jest.fn(),
            setTableTypePref: jest.fn(),
            addNotification: jest.fn(),
            removeNotification: jest.fn(),
            addSuccess: jest.fn(),
            addError: jest.fn(),
          }}
        >
          <Routes>
            <Route
              path="/deployed-workflows/:registrationId"
              element={<DeployedWorkflowDetails />}
            />
          </Routes>
        </AppLayoutContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function follows(first: Element, second: Element): boolean {
  return Boolean(
    first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING,
  );
}

/** The heading of the Executions table. */
function executionsTable(): HTMLElement {
  return screen.getByRole("heading", { name: /Executions/ });
}

beforeEach(() => {
  (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
    DETAILS,
  );
  (RegistrationAPI.getContinuousStatus as jest.Mock).mockResolvedValue(null);
  (RegistrationAPI.listRegistrationExecutions as jest.Mock).mockResolvedValue(
    [],
  );
});

describe("DeployedWorkflowDetails: the Clips section", () => {
  it("asks for the clips of the page's registration", async () => {
    (RegistrationAPI.listRegistrationClips as jest.Mock).mockResolvedValue(
      clipList([CLIP]),
    );
    renderDetails();
    await screen.findByTestId("clips-section");
    expect(RegistrationAPI.listRegistrationClips).toHaveBeenCalledWith(
      REGISTRATION_ID,
    );
  });

  it("sits between the continuous status panel and the Executions table", async () => {
    (RegistrationAPI.getContinuousStatus as jest.Mock).mockResolvedValue(
      CONTINUOUS,
    );
    (RegistrationAPI.listRegistrationClips as jest.Mock).mockResolvedValue(
      clipList([CLIP]),
    );
    renderDetails();
    const section = await screen.findByTestId("clips-section");
    const continuous = await screen.findByTestId("continuous-status-panel");

    expect(follows(continuous, section)).toBe(true);
    expect(follows(section, executionsTable())).toBe(true);
    expect(within(section).getByText("clip-1")).toBeInTheDocument();
    expect(within(section).getByText("Blurred")).toBeInTheDocument();
  });

  it("sits above the Executions table of a workflow that is not continuous", async () => {
    (RegistrationAPI.listRegistrationClips as jest.Mock).mockResolvedValue(
      clipList([CLIP]),
    );
    renderDetails();
    const section = await screen.findByTestId("clips-section");
    const details = screen.getByRole("heading", {
      name: "Registration details",
    });

    expect(screen.queryByTestId("continuous-status-panel")).toBeNull();
    expect(follows(details, section)).toBe(true);
    expect(follows(section, executionsTable())).toBe(true);
  });

  it("is absent while the workflow has no clip, and the page is as before", async () => {
    (RegistrationAPI.listRegistrationClips as jest.Mock).mockResolvedValue(
      clipList([]),
    );
    renderDetails();
    await screen.findByRole("heading", { name: /Executions/ });
    await waitFor(() =>
      expect(RegistrationAPI.listRegistrationClips).toHaveBeenCalled(),
    );

    expect(screen.queryByTestId("clips-section")).toBeNull();
    expect(screen.queryByRole("heading", { name: /^Clips/ })).toBeNull();
    expect(screen.queryByTestId("clip-video")).toBeNull();
    expect(
      screen.getAllByRole("heading").map((heading) => heading.textContent),
    ).toEqual(["Clip demo", "Registration details", "Executions (0)"]);
  });

  it("is absent when the device has no clip route", async () => {
    (RegistrationAPI.listRegistrationClips as jest.Mock).mockRejectedValue(
      new Error("Request failed with status code 404"),
    );
    renderDetails();
    await screen.findByRole("heading", { name: /Executions/ });
    await waitFor(() =>
      expect(RegistrationAPI.listRegistrationClips).toHaveBeenCalled(),
    );
    expect(screen.queryByTestId("clips-section")).toBeNull();
  });
});
