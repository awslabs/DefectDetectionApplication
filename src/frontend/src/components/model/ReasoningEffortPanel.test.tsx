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
/*
 * The reasoning effort control on the Deployed models page
 * (llamacpp-engine-support).
 *
 * **Feature: llamacpp-engine-support, Property 25: Reasoning effort control**
 * **Validates: Requirements 4.20, 15.2**
 *
 * Every case renders the real `DeployedModels` page with the raw axios layer
 * mocked by URL, like the two other tests of this directory, so the real
 * fetchers, the real reader of the device's answer and the real panel run:
 * `GET /feature-configurations` answers with the model list of the case,
 * `GET /text-generation/settings` and
 * `PUT /text-generation/settings/reasoning-effort` with the answers of the
 * case, and a request to any other address fails the case.
 *
 * The query client has the defaults of the application's own client
 * (`components/react-query.ts`) and no `retry` setting, so a request the
 * panel repeated after an error would be counted here.
 */
import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import axios, { AxiosError, AxiosResponse } from "axios";
import format from "date-fns/format";
import fc from "fast-check";

import { parseReasoningEffortSetting } from "api/TextGenerationSettingsAPI";
import { DATE_WITHOUT_TZ } from "components/date-time-format";
import {
  FeatureConfiguration,
  FeatureConfigurationType,
} from "components/workflow/types";
import { APIList, Connection } from "config/Interface";
import DeployedModels from "./DeployedModels";
import { changedSentence } from "./ReasoningEffortPanel";

/* ------------------------------------------------------------------ */
/* The device                                                          */
/* ------------------------------------------------------------------ */

const LEVELS = ["off", "low", "high", "xhigh"] as const;
type Level = (typeof LEVELS)[number];
const LABELS: Record<Level, string> = {
  off: "Off",
  low: "Low",
  high: "High",
  xhigh: "Extra high",
};

const LIST_URL = APIList.featureConfigurations;
const SETTINGS_URL = `${Connection.ENDPOINT}/text-generation/settings`;
const REASONING_EFFORT_URL = `${SETTINGS_URL}/reasoning-effort`;
const SETTINGS_QUERY_KEY = ["getReasoningEffortSetting"];

const VISION_MODEL: FeatureConfiguration = {
  type: FeatureConfigurationType.TritonModel,
  status: "READY",
  modelName: "widget-anomaly",
  defaultConfiguration: {},
};
const LEGACY_MODEL: FeatureConfiguration = {
  type: FeatureConfigurationType.LFVModel,
  status: "READY",
  modelName: "bracket-check",
  defaultConfiguration: {},
};
// Both LLM engines report their models with the type VllmModel.
const LLM_MODEL: FeatureConfiguration = {
  type: FeatureConfigurationType.VllmModel,
  status: "READY",
  modelName: "line-assistant",
  defaultConfiguration: {},
};

const CHANGED_AT = 1796860800000;

/** The document both settings routes answer with. */
function settingsDocument(
  level: Level,
  updatedAt: number | null = null,
  updatedBy: string | null = null,
): { reasoningEffort: Record<string, unknown> } {
  return {
    reasoningEffort: {
      level,
      default: "high",
      levels: [...LEVELS],
      updatedAt,
      updatedBy,
    },
  };
}

/**
 * The rule of a well-formed answer, written out here and not taken from the
 * code under test: an object whose `reasoningEffort.level` and
 * `reasoningEffort.default` are among the four levels.
 */
function isWellFormed(body: unknown): boolean {
  if (typeof body !== "object" || body === null) {
    return false;
  }
  const effort = (body as Record<string, unknown>).reasoningEffort;
  if (typeof effort !== "object" || effort === null) {
    return false;
  }
  const members = effort as Record<string, unknown>;
  return [members.level, members.default].every((value) =>
    LEVELS.some((level) => level === value),
  );
}

/** One answer of the device: a response, or the error axios rejects with. */
type Answer = () => Promise<{ data: unknown }>;

function answers(body: unknown): Answer {
  return () => Promise.resolve({ data: body });
}

/** The answer axios rejects: a response with an error status. */
function refuses(status: number, body: unknown): Answer {
  return () => {
    const error = new AxiosError(`Request failed with status code ${status}`);
    error.response = { status, data: body } as AxiosResponse;
    return Promise.reject(error);
  };
}

function unreachable(): Answer {
  return () => Promise.reject(new AxiosError("Network Error"));
}

let getSpy: jest.SpyInstance | undefined;
let putSpy: jest.SpyInstance | undefined;
let queryClients: QueryClient[] = [];

/**
 * A device with this model list, this answer to the settings request and
 * this answer to a change of the level.
 */
function mockDevice(
  models: FeatureConfiguration[],
  settings: Answer,
  change: Answer = refuses(500, { message: "no change was expected" }),
): void {
  getSpy = jest.spyOn(axios, "get").mockImplementation((url: string) => {
    if (url === LIST_URL) {
      return Promise.resolve({ data: models });
    }
    if (url === SETTINGS_URL) {
      return settings();
    }
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
  putSpy = jest.spyOn(axios, "put").mockImplementation((url: string) => {
    if (url === REASONING_EFFORT_URL) {
      return change();
    }
    return Promise.reject(new Error(`unexpected PUT ${url}`));
  });
}

function unmountPage(): void {
  cleanup();
  queryClients.forEach((queryClient) => queryClient.clear());
  queryClients = [];
  getSpy?.mockRestore();
  putSpy?.mockRestore();
  getSpy = undefined;
  putSpy = undefined;
}

afterEach(unmountPage);

function requestsTo(spy: jest.SpyInstance | undefined, url: string): number {
  return (spy?.mock.calls ?? []).filter((call) => call[0] === url).length;
}

/* ------------------------------------------------------------------ */
/* The page                                                            */
/* ------------------------------------------------------------------ */

/** Open the Deployed models page and wait for its model list. */
async function openPage(): Promise<QueryClient> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity } },
    logger: {
      log: () => undefined,
      warn: () => undefined,
      error: () => undefined,
    },
  });
  queryClients.push(queryClient);
  render(
    <QueryClientProvider client={queryClient}>
      <DeployedModels />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(getSpy).toHaveBeenCalledWith(LIST_URL));
  await waitFor(
    () =>
      expect(
        screen.queryByText("Loading deployed models"),
      ).not.toBeInTheDocument(),
    { timeout: 4000 },
  );
  return queryClient;
}

/** Let the page finish what it has started. */
async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/**
 * Where the settings request stands: "success" or "error" once the device
 * has answered it, and before that what the page is waiting for.
 */
function settingsRequest(queryClient: QueryClient): string {
  const state = queryClient.getQueryState(SETTINGS_QUERY_KEY);
  if (!state) {
    return "not asked";
  }
  return state.fetchStatus === "idle" ? state.status : state.fetchStatus;
}

/**
 * Wait until the page has taken in the device's answer to the settings
 * request, whatever the answer was. Fails for a page that never asked.
 */
async function settingsAnswered(queryClient: QueryClient): Promise<void> {
  await waitFor(
    () => expect(settingsRequest(queryClient)).toMatch(/^(success|error)$/),
    { timeout: 4000, interval: 10 },
  );
  await settle();
}

function panel(): HTMLElement {
  return screen.getByTestId("reasoning-effort-panel");
}

function radio(level: Level): HTMLInputElement {
  return within(panel()).getByRole("radio", {
    name: LABELS[level],
  }) as HTMLInputElement;
}

/** The control shows the four levels in order, with exactly this one chosen. */
function expectControl(level: Level): void {
  const group = within(panel()).getByRole("radiogroup", {
    name: "LLM reasoning effort",
  });
  const radios = within(group).getAllByRole("radio") as HTMLInputElement[];
  expect(radios).toHaveLength(LEVELS.length);
  LEVELS.forEach((candidate, index) => {
    // The radio at this place carries the level's label and its value.
    expect(radios[index]).toBe(radio(candidate));
    expect(radios[index].value).toBe(candidate);
    expect(radios[index].checked).toBe(candidate === level);
  });
}

function expectNoControl(): void {
  expect(screen.queryByTestId("reasoning-effort-panel")).toBeNull();
  expect(screen.queryByRole("radiogroup")).toBeNull();
  expect(screen.queryByRole("radio")).toBeNull();
  expect(screen.queryByText("LLM reasoning effort")).toBeNull();
  expect(
    screen.queryByText("The reasoning effort could not be changed"),
  ).toBeNull();
}

/** What the page shows today: its title, its counter and a row per model. */
function expectModelTable(models: FeatureConfiguration[]): void {
  expect(screen.getByText("Deployed models")).toBeInTheDocument();
  expect(screen.queryAllByText(`(${models.length})`).length).toBeGreaterThan(0);
  for (const model of models) {
    expect(screen.queryAllByText(model.modelName).length).toBeGreaterThan(0);
  }
}

/* ------------------------------------------------------------------ */
/* When the page asks, and what it shows                               */
/* ------------------------------------------------------------------ */

describe("the reasoning effort control of the Deployed models page", () => {
  it("is absent, and the device is not asked, for a list without an LLM model", async () => {
    const models = [VISION_MODEL, LEGACY_MODEL];
    mockDevice(models, answers(settingsDocument("low")));

    await openPage();
    await settle();

    expect(requestsTo(getSpy, SETTINGS_URL)).toBe(0);
    expectNoControl();
    expectModelTable(models);
  });

  it("is absent for a device that answers 404, which is asked once", async () => {
    const models = [VISION_MODEL, LLM_MODEL];
    mockDevice(models, refuses(404, { message: "Not Found" }));

    const queryClient = await openPage();
    await settingsAnswered(queryClient);

    expect(requestsTo(getSpy, SETTINGS_URL)).toBe(1);
    expectNoControl();
    expectModelTable(models);

    // Not asked again when the window regains focus or the network returns.
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      window.dispatchEvent(new Event("online"));
    });
    await settle();
    expect(requestsTo(getSpy, SETTINGS_URL)).toBe(1);
    expect(requestsTo(getSpy, LIST_URL)).toBe(1);
    expectNoControl();
  });

  it("shows the level in effect for a device that answers with its setting", async () => {
    const models = [VISION_MODEL, LLM_MODEL];
    mockDevice(models, answers(settingsDocument("high")));

    const queryClient = await openPage();
    await settingsAnswered(queryClient);

    expect(
      within(panel()).getByRole("heading", { name: "LLM reasoning effort" }),
    ).toBeInTheDocument();
    expectControl("high");
    LEVELS.forEach((level) => expect(radio(level)).toBeEnabled());
    // The level was never changed on this device.
    expect(within(panel()).queryByText(/^Changed/)).toBeNull();
    expect(requestsTo(getSpy, SETTINGS_URL)).toBe(1);
    expect(putSpy).not.toHaveBeenCalled();
    expectModelTable(models);
  });

  it("says when and by which account the level was changed", async () => {
    mockDevice(
      [LLM_MODEL],
      answers(settingsDocument("xhigh", CHANGED_AT, "op1")),
    );

    const queryClient = await openPage();
    await settingsAnswered(queryClient);

    expectControl("xhigh");
    expect(
      within(panel()).getByText(
        `Changed on ${format(CHANGED_AT, DATE_WITHOUT_TZ)} by op1.`,
      ),
    ).toBeInTheDocument();
  });

  it("is removed when the list no longer holds an LLM model", async () => {
    mockDevice([VISION_MODEL, LLM_MODEL], answers(settingsDocument("low")));
    const queryClient = await openPage();
    await settingsAnswered(queryClient);
    expectControl("low");

    mockDevice([VISION_MODEL], answers(settingsDocument("low")));
    await act(async () => {
      await queryClient.refetchQueries({
        queryKey: ["listFeatureConfigurations"],
      });
    });
    await settle();

    expectNoControl();
    expectModelTable([VISION_MODEL]);
    expect(requestsTo(getSpy, SETTINGS_URL)).toBe(1);
  });

  it("is removed when a later answer of the device is an error", async () => {
    mockDevice([LLM_MODEL], answers(settingsDocument("low")));
    const queryClient = await openPage();
    await settingsAnswered(queryClient);
    expectControl("low");

    mockDevice([LLM_MODEL], refuses(503, { message: "not available" }));
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: SETTINGS_QUERY_KEY });
    });
    await settle();

    expectNoControl();
    expectModelTable([LLM_MODEL]);
  });

  it("sends a chosen level to the device and then shows the stored setting", async () => {
    let deviceAnswers: (answer: { data: unknown }) => void = () => undefined;
    const change: Answer = () =>
      new Promise((resolve) => {
        deviceAnswers = resolve;
      });
    mockDevice([LLM_MODEL], answers(settingsDocument("high")), change);
    const queryClient = await openPage();
    await settingsAnswered(queryClient);

    userEvent.click(radio("low"));

    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(1));
    expect(putSpy).toHaveBeenCalledWith(REASONING_EFFORT_URL, {
      level: "low",
    });
    // Until the device answers: the requested level, and no second choice.
    await waitFor(() => expect(radio("low")).toBeDisabled());
    expectControl("low");
    LEVELS.forEach((level) => expect(radio(level)).toBeDisabled());
    userEvent.click(within(panel()).getByText("Off"));
    await settle();
    expect(putSpy).toHaveBeenCalledTimes(1);
    expectControl("low");

    await act(async () => {
      deviceAnswers({ data: settingsDocument("low", CHANGED_AT, "op1") });
    });

    await waitFor(() => expect(radio("low")).toBeEnabled());
    expectControl("low");
    LEVELS.forEach((level) => expect(radio(level)).toBeEnabled());
    expect(
      within(panel()).getByText(
        `Changed on ${format(CHANGED_AT, DATE_WITHOUT_TZ)} by op1.`,
      ),
    ).toBeInTheDocument();
    // The answer to the change is what the page shows: it does not ask again.
    await settle();
    expect(requestsTo(getSpy, SETTINGS_URL)).toBe(1);
    expect(putSpy).toHaveBeenCalledTimes(1);
  });

  it("shows the device's message for a refused change and keeps the level in effect", async () => {
    const message =
      "The reasoning effort low could not be stored (OperationalError)";
    mockDevice(
      [LLM_MODEL],
      answers(settingsDocument("high", CHANGED_AT, "op1")),
      refuses(503, { message, request_id: "r-1" }),
    );
    const queryClient = await openPage();
    await settingsAnswered(queryClient);

    userEvent.click(radio("low"));

    expect(await within(panel()).findByText(message)).toBeInTheDocument();
    expect(
      within(panel()).getByText("The reasoning effort could not be changed"),
    ).toBeInTheDocument();
    expect(putSpy).toHaveBeenCalledWith(REASONING_EFFORT_URL, {
      level: "low",
    });
    expectControl("high");
    LEVELS.forEach((level) => expect(radio(level)).toBeEnabled());
    expect(
      within(panel()).getByText(
        `Changed on ${format(CHANGED_AT, DATE_WITHOUT_TZ)} by op1.`,
      ),
    ).toBeInTheDocument();
    expect(requestsTo(getSpy, SETTINGS_URL)).toBe(1);
  });

  it("removes a refused change's message once a change is stored", async () => {
    const message = "The reasoning effort off could not be stored (IOError)";
    const outcomes = [
      refuses(503, { message }),
      answers(settingsDocument("off", CHANGED_AT, null)),
    ];
    mockDevice([LLM_MODEL], answers(settingsDocument("high")), () =>
      (outcomes.shift() as Answer)(),
    );
    const queryClient = await openPage();
    await settingsAnswered(queryClient);

    userEvent.click(radio("off"));
    expect(await within(panel()).findByText(message)).toBeInTheDocument();
    userEvent.click(radio("off"));

    await waitFor(() => expect(radio("off")).toBeChecked());
    await waitFor(() => expect(radio("off")).toBeEnabled());
    expect(within(panel()).queryByText(message)).toBeNull();
    expect(putSpy).toHaveBeenCalledTimes(2);
    // A change without a credential has a time and no account.
    expect(
      within(panel()).getByText(
        `Changed on ${format(CHANGED_AT, DATE_WITHOUT_TZ)}.`,
      ),
    ).toBeInTheDocument();
  });

  it("treats an answer to a change that is not the setting as a failed change", async () => {
    mockDevice(
      [LLM_MODEL],
      answers(settingsDocument("high")),
      answers({ reasoningEffort: { level: "medium", default: "high" } }),
    );
    const queryClient = await openPage();
    await settingsAnswered(queryClient);

    userEvent.click(radio("xhigh"));

    expect(
      await within(panel()).findByText(
        /^The device's answer is not a reasoning effort setting\./,
      ),
    ).toBeInTheDocument();
    expectControl("high");
    LEVELS.forEach((level) => expect(radio(level)).toBeEnabled());
  });

  /* ---------------------------------------------------------------- */
  /* Property 25                                                       */
  /* ---------------------------------------------------------------- */

  it("asks exactly when the list holds an LLM model and shows the control exactly for a well-formed answer (Property 25)", async () => {
    const levelArb = fc.constantFrom(...LEVELS);

    const modelArb: fc.Arbitrary<FeatureConfiguration> = fc
      .tuple(
        fc.constantFrom(
          FeatureConfigurationType.LFVModel,
          FeatureConfigurationType.TritonModel,
          FeatureConfigurationType.VllmModel,
        ),
        fc.constantFrom("READY", "LOADING", "FAILED"),
        fc.hexaString({ minLength: 4, maxLength: 10 }),
      )
      .map(([type, status, suffix]) => ({
        type,
        status,
        modelName: `${
          type === FeatureConfigurationType.VllmModel ? "llm" : "model"
        }-${suffix}`,
        defaultConfiguration: {},
      }));
    // At most four entries: every row is on the first page of the table.
    const modelsArb = fc.uniqueArray(modelArb, {
      selector: (model) => model.modelName,
      minLength: 0,
      maxLength: 4,
    });

    // A well-formed document: `level` and `default` among the four levels.
    // Its other members are data too and may be anything.
    const documentArb = fc.record({
      level: levelArb,
      default: levelArb,
      levels: fc.oneof(fc.constant([...LEVELS]), fc.jsonValue()),
      updatedAt: fc.oneof(
        fc.constant(null),
        fc.integer({ min: 0, max: 4102444800000 }),
        fc.jsonValue(),
      ),
      updatedBy: fc.oneof(fc.constant(null), fc.string(), fc.jsonValue()),
    });

    const notALevelArb = fc.oneof(
      fc.constantFrom<unknown>(
        "medium",
        "LOW",
        " low ",
        "",
        null,
        2,
        true,
        ["low"],
        { level: "low" },
      ),
      fc.string().filter((text) => !LEVELS.some((level) => level === text)),
    );
    // A document that is not well-formed: one of the two members is absent
    // or holds something else, or the setting itself is not an object.
    const malformedDocumentArb = fc.oneof(
      fc.tuple(documentArb, notALevelArb).map(([document, level]) => ({
        reasoningEffort: { ...document, level },
      })),
      fc.tuple(documentArb, notALevelArb).map(([document, other]) => ({
        reasoningEffort: { ...document, default: other },
      })),
      documentArb.map(({ level, ...rest }) => ({ reasoningEffort: rest })),
      documentArb.map(({ default: _default, ...rest }) => ({
        reasoningEffort: rest,
      })),
      // The members one level too high: not the device's document.
      documentArb,
      fc
        .constantFrom<unknown>(null, "low", ["low", "high"], 3)
        .map((reasoningEffort) => ({ reasoningEffort })),
    );

    // What the device answers the settings request with. The answer may
    // depend on the model list: the two other tests of this directory answer
    // every request with the list.
    type Case =
      | { kind: "document"; level: Level; answer: (models: unknown) => Answer }
      | { kind: "other"; answer: (models: unknown) => Answer };

    const wellFormedCaseArb = documentArb.map(
      (document): Case => ({
        kind: "document",
        level: document.level,
        answer: () => answers({ reasoningEffort: document }),
      }),
    );
    const modelListCaseArb = fc.constant<Case>({
      kind: "other",
      answer: (models) => answers(models),
    });
    const otherValueCaseArb = fc
      .oneof(
        fc.constantFrom<unknown>(null, {}, [], "", "high", 0, true),
        fc.string(),
        malformedDocumentArb,
        fc.jsonValue().filter((value) => !isWellFormed(value)),
      )
      .map((body): Case => ({ kind: "other", answer: () => answers(body) }));
    // An error status, whatever its body holds.
    const errorStatusCaseArb = fc
      .tuple(
        fc.constantFrom(400, 401, 403, 404, 500, 502, 503),
        fc.oneof(
          fc.constant<unknown>({ message: "Not Found" }),
          documentArb.map((document) => ({ reasoningEffort: document })),
        ),
      )
      .map(
        ([status, body]): Case => ({
          kind: "other",
          answer: () => refuses(status, body),
        }),
      );
    const noAnswerCaseArb = fc.constant<Case>({
      kind: "other",
      answer: unreachable,
    });
    const caseArb = fc.oneof(
      { arbitrary: wellFormedCaseArb, weight: 5 },
      { arbitrary: modelListCaseArb, weight: 1 },
      { arbitrary: otherValueCaseArb, weight: 3 },
      { arbitrary: errorStatusCaseArb, weight: 3 },
      { arbitrary: noAnswerCaseArb, weight: 1 },
    );

    await fc.assert(
      fc.asyncProperty(modelsArb, caseArb, async (models, settings) => {
        unmountPage();
        mockDevice(models, settings.answer(models));
        const hasLlmModel = models.some(
          (model) => model.type === FeatureConfigurationType.VllmModel,
        );

        const queryClient = await openPage();
        if (hasLlmModel) {
          await settingsAnswered(queryClient);
        } else {
          await settle();
        }

        // Asked exactly when the list holds an LLM model, and then once.
        expect(requestsTo(getSpy, SETTINGS_URL)).toBe(hasLlmModel ? 1 : 0);
        expect(requestsTo(getSpy, LIST_URL)).toBe(1);
        expect(putSpy).not.toHaveBeenCalled();
        // Shown exactly for a well-formed answer, with its level selected.
        if (hasLlmModel && settings.kind === "document") {
          expectControl(settings.level);
        } else {
          expectNoControl();
        }
        // The rest of the page is what it is today.
        expectModelTable(models);
      }),
      { numRuns: 100 },
    );
  }, 120000);
});

/* ------------------------------------------------------------------ */
/* The reader of the device's answer                                   */
/* ------------------------------------------------------------------ */

describe("parseReasoningEffortSetting", () => {
  it("returns the setting of the device's document", () => {
    expect(
      parseReasoningEffortSetting(settingsDocument("low", CHANGED_AT, "op1")),
    ).toEqual({
      reasoningEffort: {
        level: "low",
        default: "high",
        updatedAt: CHANGED_AT,
        updatedBy: "op1",
      },
    });
    expect(parseReasoningEffortSetting(settingsDocument("high"))).toEqual({
      reasoningEffort: {
        level: "high",
        default: "high",
        updatedAt: null,
        updatedBy: null,
      },
    });
  });

  it.each<[string, unknown]>([
    ["null", null],
    ["nothing", undefined],
    ["a string", "low"],
    ["an empty object", {}],
    ["a model list", [LLM_MODEL]],
    ["a setting that is a string", { reasoningEffort: "low" }],
    ["a setting that is null", { reasoningEffort: null }],
    ["a setting that is a list", { reasoningEffort: ["low", "high"] }],
    ["a level outside the four", settingsDocument("medium" as Level)],
    ["a level in another case", settingsDocument("LOW" as Level)],
    ["a level with spaces", settingsDocument(" low " as Level)],
    ["no level", { reasoningEffort: { default: "high" } }],
    ["no default", { reasoningEffort: { level: "low" } }],
    [
      "a default outside the four",
      { reasoningEffort: { level: "low", default: "medium" } },
    ],
    ["the members without the setting", { level: "low", default: "high" }],
  ])("returns null for %s", (_name, body) => {
    expect(parseReasoningEffortSetting(body)).toBeNull();
  });

  it.each<[string, unknown, unknown, number | null, string | null]>([
    ["a time that is not a number", "2026-12-12", "op1", null, "op1"],
    ["a time that is not a date", 8.64e15 + 1, "op1", null, "op1"],
    ["an account that is not a string", CHANGED_AT, 7, CHANGED_AT, null],
    ["an empty account", CHANGED_AT, "", CHANGED_AT, null],
  ])(
    "reads %s as unknown and keeps the level",
    (_name, updatedAt, updatedBy, expectedAt, expectedBy) => {
      expect(
        parseReasoningEffortSetting({
          reasoningEffort: {
            level: "low",
            default: "high",
            updatedAt,
            updatedBy,
          },
        }),
      ).toEqual({
        reasoningEffort: {
          level: "low",
          default: "high",
          updatedAt: expectedAt,
          updatedBy: expectedBy,
        },
      });
    },
  );
});

describe("changedSentence", () => {
  const setting = (
    updatedAt: number | null,
    updatedBy: string | null,
  ): Parameters<typeof changedSentence>[0] => ({
    reasoningEffort: { level: "low", default: "high", updatedAt, updatedBy },
  });

  it("names only the known parts", () => {
    expect(changedSentence(setting(null, null))).toBeNull();
    expect(changedSentence(setting(CHANGED_AT, null))).toBe(
      `Changed on ${format(CHANGED_AT, DATE_WITHOUT_TZ)}.`,
    );
    expect(changedSentence(setting(null, "op1"))).toBe("Changed by op1.");
    expect(changedSentence(setting(CHANGED_AT, "op1"))).toBe(
      `Changed on ${format(CHANGED_AT, DATE_WITHOUT_TZ)} by op1.`,
    );
  });
});
