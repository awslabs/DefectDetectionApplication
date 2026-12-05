/*
 * The Triggers column of the deployed-workflows list: the device's on/off
 * switch of a workflow's MQTT and OPC UA triggers.
 *
 * The API is mocked at the module boundary, like the other list tests.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import * as RegistrationAPI from "api/WorkflowRegistrationAPI";
import type {
  TriggerSwitch,
  WorkflowRegistration,
} from "api/WorkflowRegistrationAPI";
import { AppLayoutContext } from "components/layout/AppLayoutContext";
import ListDeployedWorkflows from "./ListDeployedWorkflows";

jest.mock("api/WorkflowRegistrationAPI");

const ON: TriggerSwitch = {
  workflowId: "wf-alpha",
  enabled: true,
  disabledAt: null,
  disabledBy: null,
  configurationDisabled: false,
};
const OFF: TriggerSwitch = {
  ...ON,
  enabled: false,
  disabledAt: 1790000000000,
  disabledBy: "op1@example.com",
};

function registration(
  overrides: Partial<WorkflowRegistration> = {},
): WorkflowRegistration {
  return {
    registrationId: "wf-alpha:3",
    workflowId: "wf-alpha",
    name: "Line 1 check",
    version: "3",
    arch: "arm64",
    artifactPath: "/aws_dda/workflows/wf-alpha/3",
    status: "registered",
    registeredAt: 1700000000,
    triggerSwitch: ON,
    ...overrides,
  };
}

const PLAIN = registration({
  registrationId: "wf-plain:1",
  workflowId: "wf-plain",
  name: "Manual check",
  triggerSwitch: undefined,
});

function renderList(): { addError: jest.Mock } {
  const addError = jest.fn();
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
      <MemoryRouter initialEntries={["/deployed-workflows"]}>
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
            addError,
          }}
        >
          <ListDeployedWorkflows />
        </AppLayoutContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { addError };
}

function rowOf(linkName: string): HTMLElement {
  return screen.getByRole("link", { name: linkName }).closest("tr")!;
}

describe("the Triggers column", () => {
  it("shows a switch only for workflows with subscribed triggers", async () => {
    (RegistrationAPI.listWorkflowRegistrations as jest.Mock).mockResolvedValue([
      registration(),
      PLAIN,
    ]);
    renderList();
    const toggle = await screen.findByRole("checkbox", {
      name: "Triggers of Line 1 check",
    });
    expect(toggle).toBeChecked();
    expect(within(rowOf("Line 1 check")).getByText("On")).toBeInTheDocument();
    expect(
      within(rowOf("Manual check")).queryByRole("checkbox"),
    ).not.toBeInTheDocument();
  });

  it("switches the triggers off, and updates every row of the same workflow", async () => {
    const otherVersion = registration({
      registrationId: "wf-alpha:4",
      version: "4",
      name: "Line 1 check v4",
    });
    (RegistrationAPI.listWorkflowRegistrations as jest.Mock).mockResolvedValue([
      registration(),
      otherVersion,
      PLAIN,
    ]);
    (RegistrationAPI.setWorkflowTriggersEnabled as jest.Mock).mockResolvedValue(
      OFF,
    );
    renderList();
    userEvent.click(
      await screen.findByRole("checkbox", { name: "Triggers of Line 1 check" }),
    );
    await waitFor(() =>
      expect(RegistrationAPI.setWorkflowTriggersEnabled).toHaveBeenCalledWith(
        "wf-alpha:3",
        false,
      ),
    );
    await waitFor(() =>
      expect(
        screen.getByRole("checkbox", { name: "Triggers of Line 1 check" }),
      ).not.toBeChecked(),
    );
    expect(within(rowOf("Line 1 check")).getByText("Off")).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: "Triggers of Line 1 check v4" }),
    ).not.toBeChecked();
    // The list is not refetched (the device's answer is the new state).
    expect(RegistrationAPI.listWorkflowRegistrations).toHaveBeenCalledTimes(1);
  });

  it("switches switched-off triggers back on", async () => {
    (RegistrationAPI.listWorkflowRegistrations as jest.Mock).mockResolvedValue([
      registration({ triggerSwitch: OFF }),
    ]);
    (RegistrationAPI.setWorkflowTriggersEnabled as jest.Mock).mockResolvedValue(
      ON,
    );
    renderList();
    const toggle = await screen.findByRole("checkbox", {
      name: "Triggers of Line 1 check",
    });
    expect(toggle).not.toBeChecked();
    userEvent.click(toggle);
    await waitFor(() =>
      expect(RegistrationAPI.setWorkflowTriggersEnabled).toHaveBeenCalledWith(
        "wf-alpha:3",
        true,
      ),
    );
    await waitFor(() =>
      expect(
        screen.getByRole("checkbox", { name: "Triggers of Line 1 check" }),
      ).toBeChecked(),
    );
  });

  it("reports a refused change and keeps the device's state", async () => {
    (RegistrationAPI.listWorkflowRegistrations as jest.Mock).mockResolvedValue([
      registration(),
    ]);
    (RegistrationAPI.setWorkflowTriggersEnabled as jest.Mock).mockRejectedValue(
      {
        response: {
          status: 503,
          data: {
            message:
              "The triggers of workflow wf-alpha could not be switched off (OperationalError)",
          },
        },
      },
    );
    const { addError } = renderList();
    userEvent.click(
      await screen.findByRole("checkbox", { name: "Triggers of Line 1 check" }),
    );
    await waitFor(() => expect(addError).toHaveBeenCalledTimes(1));
    render(<>{addError.mock.calls[0][0].content}</>);
    expect(
      screen.getByText(
        "The triggers could not be switched off: The triggers of workflow wf-alpha could not be switched off (OperationalError)",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: "Triggers of Line 1 check" }),
    ).toBeChecked();
  });

  it("says when the component configuration disables the workflow", async () => {
    (RegistrationAPI.listWorkflowRegistrations as jest.Mock).mockResolvedValue([
      registration({ triggerSwitch: { ...ON, configurationDisabled: true } }),
    ]);
    renderList();
    await screen.findByRole("checkbox", { name: "Triggers of Line 1 check" });
    expect(
      within(rowOf("Line 1 check")).getByText(
        "Disabled in the component configuration",
      ),
    ).toBeInTheDocument();
  });
});
