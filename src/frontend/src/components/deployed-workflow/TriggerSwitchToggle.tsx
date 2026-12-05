/*
 *  Copyright 2025 Amazon Web Services, Inc.
 *
 *  Licensed under the Apache License, Version 2.0 (the "License");
 *  you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an "AS IS" BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 *  See the License for the specific language governing permissions and
 *  limitations under the License.
 */
/**
 * The on/off toggle of a deployed workflow's MQTT and OPC UA triggers, used
 * by the deployed-workflows list and the details page. A change is sent to
 * the device and, once it answers, written into both pages' cached
 * registrations: every listed registration of the same workflow (the switch
 * belongs to the workflow, not to one version) and this registration's
 * details.
 */
import { Toggle } from "@cloudscape-design/components";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  TriggerSwitch,
  WorkflowRegistration,
  WorkflowRegistrationDetails,
  setWorkflowTriggersEnabled,
} from "api/WorkflowRegistrationAPI";
import { apiErrorMessage } from "components/image-source/stream/streamForm";

/** The react-query key of the deployed-workflows list. */
export const REGISTRATIONS_QUERY_KEY = ["listWorkflowRegistrations"];

/** The react-query key of one registration's details. */
export function registrationQueryKey(registrationId: string): unknown[] {
  return ["getWorkflowRegistration", registrationId];
}

interface TriggerSwitchToggleProps {
  registrationId: string;
  triggerSwitch: TriggerSwitch;
  /** The toggle's accessible name. */
  ariaLabel: string;
  /** Called with a readable message when the device refuses a change. */
  onError: (message: string) => void;
  /** Called when the device has applied a change. */
  onChanged?: () => void;
}

export default function TriggerSwitchToggle({
  registrationId,
  triggerSwitch,
  ariaLabel,
  onError,
  onChanged,
}: TriggerSwitchToggleProps): JSX.Element {
  const queryClient = useQueryClient();
  const change = useMutation({
    mutationFn: (enabled: boolean) =>
      setWorkflowTriggersEnabled(registrationId, enabled),
    onSuccess: (next) => {
      queryClient.setQueryData<WorkflowRegistration[]>(
        REGISTRATIONS_QUERY_KEY,
        (registrations) =>
          registrations?.map((registration) =>
            registration.triggerSwitch &&
            registration.workflowId === next.workflowId
              ? { ...registration, triggerSwitch: next }
              : registration,
          ),
      );
      queryClient.setQueryData<WorkflowRegistrationDetails>(
        registrationQueryKey(registrationId),
        (details) => (details ? { ...details, triggerSwitch: next } : details),
      );
      onChanged?.();
    },
    onError: (error, enabled) => {
      onError(
        `${
          enabled
            ? "The triggers could not be switched on"
            : "The triggers could not be switched off"
        }: ${apiErrorMessage(error)}`,
      );
    },
  });
  // While the device has not answered, show the requested position.
  const checked =
    change.isLoading && change.variables !== undefined
      ? change.variables
      : triggerSwitch.enabled;
  return (
    <Toggle
      checked={checked}
      disabled={change.isLoading}
      ariaLabel={ariaLabel}
      onChange={({ detail }): void => change.mutate(detail.checked)}
    >
      {checked ? "On" : "Off"}
    </Toggle>
  );
}
