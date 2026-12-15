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
import axios from "axios";
import { Connection } from "config/Interface";

// Endpoint constants are built locally from the read-only Connection export
// so config/Interface.tsx stays untouched.
const SETTINGS_ENDPOINT = `${Connection.ENDPOINT}/text-generation/settings`;
const REASONING_EFFORT_ENDPOINT = `${SETTINGS_ENDPOINT}/reasoning-effort`;

/** The reasoning effort levels of a llama.cpp model, in the device's order. */
export const REASONING_EFFORT_LEVELS = ["off", "low", "high", "xhigh"] as const;

export type ReasoningEffortLevel = (typeof REASONING_EFFORT_LEVELS)[number];

/**
 * The device's reasoning effort setting: the document both settings routes
 * answer with, reduced to what the device UI reads. Only a device whose
 * text-generation engine is llama.cpp serves the routes.
 */
export interface ReasoningEffortSetting {
  reasoningEffort: {
    /** The level of every request to a llama.cpp model that names none. */
    level: ReasoningEffortLevel;
    /** The level in effect until one is chosen on the device. */
    default: ReasoningEffortLevel;
    /** Epoch milliseconds of the last change; null until there is one. */
    updatedAt: number | null;
    /** The account that made it; null until then, and under open access. */
    updatedBy: string | null;
  };
}

/** The largest epoch-milliseconds value that is a date. */
const MAX_DATE_MS = 8.64e15;

export function isReasoningEffortLevel(
  value: unknown,
): value is ReasoningEffortLevel {
  return REASONING_EFFORT_LEVELS.some((level) => level === value);
}

/**
 * Read an answer of the settings routes as data. The setting, for an object
 * whose `reasoningEffort.level` and `reasoningEffort.default` are among the
 * four levels; null for anything else. A time that is not a date and an
 * account that is not a name are read as unknown.
 */
export function parseReasoningEffortSetting(
  body: unknown,
): ReasoningEffortSetting | null {
  if (typeof body !== "object" || body === null) {
    return null;
  }
  const effort = (body as { reasoningEffort?: unknown }).reasoningEffort;
  if (typeof effort !== "object" || effort === null) {
    return null;
  }
  const members = effort as Record<string, unknown>;
  const { level, default: defaultLevel, updatedAt, updatedBy } = members;
  if (!isReasoningEffortLevel(level) || !isReasoningEffortLevel(defaultLevel)) {
    return null;
  }
  return {
    reasoningEffort: {
      level,
      default: defaultLevel,
      updatedAt:
        typeof updatedAt === "number" && Math.abs(updatedAt) <= MAX_DATE_MS
          ? updatedAt
          : null,
      updatedBy:
        typeof updatedBy === "string" && updatedBy.length > 0
          ? updatedBy
          : null,
    },
  };
}

/**
 * The device's reasoning effort setting, or null when the device answers
 * with anything else. A device without the route answers 404, which rejects.
 */
export async function getReasoningEffortSetting(): Promise<ReasoningEffortSetting | null> {
  const { data } = await axios.get<unknown>(SETTINGS_ENDPOINT);
  return parseReasoningEffortSetting(data);
}

/**
 * Store the reasoning effort of the device's llama.cpp models. The level
 * applies from the next request that names none and stays in effect across
 * restarts. Resolves with the stored setting, and rejects when the device
 * refuses the change or answers with anything but its setting.
 */
export async function setReasoningEffort(
  level: ReasoningEffortLevel,
): Promise<ReasoningEffortSetting> {
  const { data } = await axios.put<unknown>(REASONING_EFFORT_ENDPOINT, {
    level,
  });
  const setting = parseReasoningEffortSetting(data);
  if (setting === null) {
    throw new Error(
      "The device's answer is not a reasoning effort setting. Reload the page to see the level in effect.",
    );
  }
  return setting;
}
