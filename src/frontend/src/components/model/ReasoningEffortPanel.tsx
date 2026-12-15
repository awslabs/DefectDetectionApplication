/*
 *
 * Copyright 2026 Amazon Web Services, Inc.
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
 * The reasoning effort of the device's llama.cpp models, on the Deployed
 * models page: the level in effect, a control to change it, and when and by
 * which account it was changed.
 *
 * The device's answer is read as data. The panel renders nothing unless the
 * device answers with its setting, so a device that does not serve the
 * settings route (any image without the llama.cpp engine answers 404) shows
 * the page as before.
 */
import format from "date-fns/format";
import {
  Alert,
  Box,
  Container,
  Header,
  RadioGroup,
  SpaceBetween,
} from "@cloudscape-design/components";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  REASONING_EFFORT_LEVELS,
  ReasoningEffortLevel,
  ReasoningEffortSetting,
  getReasoningEffortSetting,
  isReasoningEffortLevel,
  setReasoningEffort,
} from "api/TextGenerationSettingsAPI";
import { DATE_WITHOUT_TZ } from "components/date-time-format";
import { apiErrorMessage } from "components/image-source/stream/streamForm";

/** The react-query key of the device's reasoning effort setting. */
export const REASONING_EFFORT_QUERY_KEY = ["getReasoningEffortSetting"];

const LEVEL_LABELS: Record<ReasoningEffortLevel, string> = {
  off: "Off",
  low: "Low",
  high: "High",
  xhigh: "Extra high",
};

/**
 * "Changed on <date> by <account>." with the known parts only, or null for
 * a level that was never changed on the device.
 */
export function changedSentence(
  setting: ReasoningEffortSetting,
): string | null {
  const { updatedAt, updatedBy } = setting.reasoningEffort;
  if (updatedAt === null && updatedBy === null) {
    return null;
  }
  const when =
    updatedAt === null ? "" : ` on ${format(updatedAt, DATE_WITHOUT_TZ)}`;
  const who = updatedBy === null ? "" : ` by ${updatedBy}`;
  return `Changed${when}${who}.`;
}

interface ReasoningEffortPanelProps {
  /** Whether the device lists an LLM model; the device is asked only then. */
  enabled: boolean;
}

export default function ReasoningEffortPanel({
  enabled,
}: ReasoningEffortPanelProps): JSX.Element | null {
  const queryClient = useQueryClient();
  // One request per visit of the page: no retry, and no new request when the
  // window regains focus or the network returns, which react-query would
  // otherwise send for a request that failed.
  const settingQuery = useQuery({
    queryKey: REASONING_EFFORT_QUERY_KEY,
    queryFn: getReasoningEffortSetting,
    enabled,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const change = useMutation({
    mutationFn: setReasoningEffort,
    onSuccess: (next) => {
      queryClient.setQueryData<ReasoningEffortSetting | null>(
        REASONING_EFFORT_QUERY_KEY,
        next,
      );
    },
  });

  const setting = settingQuery.data;
  if (!enabled || settingQuery.isError || !setting) {
    return null;
  }

  // While the device has not answered, show the requested level.
  const selected =
    change.isLoading && change.variables !== undefined
      ? change.variables
      : setting.reasoningEffort.level;
  const changed = changedSentence(setting);
  return (
    <Container
      data-testid="reasoning-effort-panel"
      header={
        <Header
          variant="h2"
          description="How much the LLM models on this device reason before they answer a request that names no level of its own. A change applies from the next request and stays in effect across restarts."
        >
          LLM reasoning effort
        </Header>
      }
    >
      <SpaceBetween size="m">
        {change.isError && (
          <Alert
            type="error"
            header="The reasoning effort could not be changed"
            dismissible
            onDismiss={(): void => change.reset()}
          >
            {apiErrorMessage(change.error)}
          </Alert>
        )}
        <RadioGroup
          ariaLabel="LLM reasoning effort"
          value={selected}
          items={REASONING_EFFORT_LEVELS.map((level) => ({
            value: level,
            label: LEVEL_LABELS[level],
            disabled: change.isLoading,
          }))}
          onChange={({ detail }): void => {
            if (isReasoningEffortLevel(detail.value)) {
              change.mutate(detail.value);
            }
          }}
        />
        {changed && <Box color="text-body-secondary">{changed}</Box>}
      </SpaceBetween>
    </Container>
  );
}
