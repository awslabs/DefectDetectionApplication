/*
 * The Triggers panel of a deployed workflow whose MQTT or OPC UA triggers are
 * subscribed on the device: the device's on/off switch.
 *
 * The API is mocked at the module boundary, like the other details tests.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import format from "date-fns/format";
import * as RegistrationAPI from "api/WorkflowRegistrationAPI";
import type {
  TriggerSwitch,
  WorkflowRegistrationDetails,
} from "api/WorkflowRegistrationAPI";
import { DATE_WITHOUT_TZ } from "components/date-time-format";
import { AppLayoutContext } from "components/layout/AppLayoutContext";
import DeployedWorkflowDetails from "./DeployedWorkflowDetails";
import { switchedOffSentence } from "./TriggerSwitchPanel";

jest.mock("api/WorkflowRegistrationAPI");

const REGISTRATION_ID = "wf-alpha:3";
const ON: TriggerSwitch = {
  workflowId: "wf-alpha",
  enabled: true,
  disabledAt: null,
  disabledBy: null,
  configurationDisabled: false,
};
const DISABLED_AT = 1790000000000;
const OFF: TriggerSwitch = {
  ...ON,
  enabled: false,
  disabledAt: DISABLED_AT,
  disabledBy: "op1@example.com",
};

/** A registration's details; `null` = no `triggerSwitch` field. */
function details(
  triggerSwitch: TriggerSwitch | null = ON,
): WorkflowRegistrationDetails {
  return {
    registrationId: REGISTRATION_ID,
    workflowId: "wf-alpha",
    name: "Line 1 check",
    version: "3",
    arch: "arm64",
    artifactPath: "/aws_dda/workflows/wf-alpha/3",
    status: "registered",
    registeredAt: 1700000000,
    executions: [],
    ...(triggerSwitch ? { triggerSwitch } : {}),
  };
}

function renderDetails(): void {
  const queryClient = new QueryClient({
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

function panel(): HTMLElement {
  return screen.getByTestId("trigger-switch-panel");
}

beforeEach(() => {
  (RegistrationAPI.getContinuousStatus as jest.Mock).mockResolvedValue(null);
});

describe("the Triggers panel", () => {
  it("is shown with the switch on for a workflow with subscribed triggers", async () => {
    (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
      details(),
    );
    renderDetails();
    expect(await screen.findByText("Triggers")).toBeInTheDocument();
    expect(
      within(panel()).getByRole("checkbox", { name: "Triggers" }),
    ).toBeChecked();
    expect(within(panel()).getByText("On")).toBeInTheDocument();
    expect(within(panel()).queryByText(/Switched off/)).toBeNull();
  });

  it("is absent for a workflow without subscribed triggers", async () => {
    (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
      details(null),
    );
    renderDetails();
    await screen.findByText("Registration details");
    expect(screen.queryByTestId("trigger-switch-panel")).toBeNull();
  });

  it("switches the triggers off and says since when and by whom", async () => {
    (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
      details(),
    );
    (RegistrationAPI.setWorkflowTriggersEnabled as jest.Mock).mockResolvedValue(
      OFF,
    );
    renderDetails();
    userEvent.click(await screen.findByRole("checkbox", { name: "Triggers" }));
    await waitFor(() =>
      expect(RegistrationAPI.setWorkflowTriggersEnabled).toHaveBeenCalledWith(
        REGISTRATION_ID,
        false,
      ),
    );
    await waitFor(() =>
      expect(
        within(panel()).getByRole("checkbox", { name: "Triggers" }),
      ).not.toBeChecked(),
    );
    expect(
      within(panel()).getByText(
        new RegExp(
          `^Switched off on ${format(
            DISABLED_AT,
            DATE_WITHOUT_TZ,
          )} by op1@example\\.com\\.`,
        ),
      ),
    ).toBeInTheDocument();
    // A manual run stays possible.
    expect(
      screen.getByRole("button", { name: "Run workflow" }),
    ).toBeInTheDocument();
  });

  it("switches switched-off triggers back on", async () => {
    (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
      details(OFF),
    );
    (RegistrationAPI.setWorkflowTriggersEnabled as jest.Mock).mockResolvedValue(
      ON,
    );
    renderDetails();
    const toggle = await screen.findByRole("checkbox", { name: "Triggers" });
    expect(toggle).not.toBeChecked();
    userEvent.click(toggle);
    await waitFor(() =>
      expect(
        within(panel()).getByRole("checkbox", { name: "Triggers" }),
      ).toBeChecked(),
    );
    expect(RegistrationAPI.setWorkflowTriggersEnabled).toHaveBeenCalledWith(
      REGISTRATION_ID,
      true,
    );
    expect(within(panel()).queryByText(/Switched off/)).toBeNull();
  });

  it("shows a refused change in the panel", async () => {
    (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
      details(),
    );
    (RegistrationAPI.setWorkflowTriggersEnabled as jest.Mock).mockRejectedValue(
      {
        response: { status: 503, data: { message: "database is locked" } },
      },
    );
    renderDetails();
    userEvent.click(await screen.findByRole("checkbox", { name: "Triggers" }));
    expect(
      await within(panel()).findByText(
        "The triggers could not be switched off: database is locked",
      ),
    ).toBeInTheDocument();
    expect(
      within(panel()).getByRole("checkbox", { name: "Triggers" }),
    ).toBeChecked();
  });

  it("clears a refused change's message once a retry succeeds", async () => {
    (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
      details(),
    );
    (RegistrationAPI.setWorkflowTriggersEnabled as jest.Mock)
      .mockRejectedValueOnce({
        response: { status: 503, data: { message: "database is locked" } },
      })
      .mockResolvedValueOnce(OFF);
    renderDetails();
    userEvent.click(await screen.findByRole("checkbox", { name: "Triggers" }));
    const message =
      "The triggers could not be switched off: database is locked";
    expect(await within(panel()).findByText(message)).toBeInTheDocument();
    userEvent.click(
      within(panel()).getByRole("checkbox", { name: "Triggers" }),
    );
    await waitFor(() =>
      expect(
        within(panel()).getByRole("checkbox", { name: "Triggers" }),
      ).not.toBeChecked(),
    );
    // React renders the device's answer in two steps, in either order: the
    // switch from the query cache, the message from the panel's own state.
    // So the test waits for each.
    await waitFor(() =>
      expect(within(panel()).queryByText(message)).toBeNull(),
    );
  });

  it("warns when the component configuration disables the workflow", async () => {
    (RegistrationAPI.getWorkflowRegistration as jest.Mock).mockResolvedValue(
      details({ ...ON, configurationDisabled: true }),
    );
    renderDetails();
    expect(
      await screen.findByText("Disabled in the component configuration"),
    ).toBeInTheDocument();
    expect(
      within(panel()).getByText(/configuration \(WorkflowDisabled\) disables/),
    ).toBeInTheDocument();
  });
});

describe("switchedOffSentence", () => {
  it("names only the known parts", () => {
    expect(
      switchedOffSentence({ ...OFF, disabledAt: null, disabledBy: null }),
    ).toBe("Switched off.");
    expect(switchedOffSentence({ ...OFF, disabledAt: null })).toBe(
      "Switched off by op1@example.com.",
    );
    expect(switchedOffSentence({ ...OFF, disabledBy: null })).toBe(
      `Switched off on ${format(DISABLED_AT, DATE_WITHOUT_TZ)}.`,
    );
  });
});
