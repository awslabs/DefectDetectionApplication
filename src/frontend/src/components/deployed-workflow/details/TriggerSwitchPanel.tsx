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
 * The Triggers panel of a deployed workflow whose MQTT or OPC UA triggers
 * are subscribed on the device: the device's on/off switch, when and by whom
 * the triggers were switched off, and whether the LocalServer component
 * configuration (`WorkflowDisabled`) disables the workflow regardless.
 */
import * as React from "react";
import format from "date-fns/format";
import {
  Alert,
  Box,
  Container,
  Header,
  SpaceBetween,
} from "@cloudscape-design/components";
import { TriggerSwitch } from "api/WorkflowRegistrationAPI";
import { DATE_WITHOUT_TZ } from "components/date-time-format";
import TriggerSwitchToggle from "../TriggerSwitchToggle";

/** "Switched off on <date> by <account>." with the known parts only. */
export function switchedOffSentence(triggerSwitch: TriggerSwitch): string {
  const when = triggerSwitch.disabledAt
    ? ` on ${format(triggerSwitch.disabledAt, DATE_WITHOUT_TZ)}`
    : "";
  const who = triggerSwitch.disabledBy ? ` by ${triggerSwitch.disabledBy}` : "";
  return `Switched off${when}${who}.`;
}

interface TriggerSwitchPanelProps {
  registrationId: string;
  triggerSwitch: TriggerSwitch;
}

export default function TriggerSwitchPanel({
  registrationId,
  triggerSwitch,
}: TriggerSwitchPanelProps): JSX.Element {
  const [error, setError] = React.useState<string | null>(null);
  return (
    <Container
      data-testid="trigger-switch-panel"
      header={
        <Header
          variant="h2"
          description="MQTT and OPC UA messages start runs of this workflow only while its triggers are on. Manual runs are not affected."
        >
          Triggers
        </Header>
      }
    >
      <SpaceBetween size="m">
        {error && (
          <Alert
            type="error"
            dismissible
            onDismiss={(): void => setError(null)}
          >
            {error}
          </Alert>
        )}
        {triggerSwitch.configurationDisabled && (
          <Alert
            type="warning"
            header="Disabled in the component configuration"
          >
            The LocalServer component configuration (WorkflowDisabled) disables
            this workflow, so its triggers start no runs whatever this switch
            shows. Remove that entry with a configuration deployment to enable
            the workflow again.
          </Alert>
        )}
        <TriggerSwitchToggle
          registrationId={registrationId}
          triggerSwitch={triggerSwitch}
          ariaLabel="Triggers"
          onError={setError}
          onChanged={(): void => setError(null)}
        />
        {!triggerSwitch.enabled && (
          <Box color="text-body-secondary">
            {switchedOffSentence(triggerSwitch)} Trigger messages are discarded
            until the triggers are switched on again, and they are not replayed
            then. The switch stays off across restarts and also applies to new
            versions of this workflow.
          </Box>
        )}
      </SpaceBetween>
    </Container>
  );
}
