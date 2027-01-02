/*
 *
 * Copyright 2027 Amazon Web Services, Inc.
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
 * The layout's banner of a Standstill, and its read of GET /system/gpu-power
 * (rainier-vl-engine-support, design DD19 and section 7).
 *
 * The layout is rendered under the application's createQueryClient(), in a
 * router of the test's own with two pages. axios's `get` is replaced and
 * answers by the address of a request, so getGpuPower() of
 * api/SystemHealthAPI runs for real, with its flag, and a case counts the
 * requests that reach the route. Each case begins with the flag unset.
 *
 * The clock is Jest's: the 20 s between two reads, the time limit of a read,
 * and the 5 min after which react-query drops a query that nothing reads,
 * pass when a case says so.
 */
import { act, render, RenderResult, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import FlashbarWrapper from "@cloudscape-design/components/test-utils/dom/flashbar";
import { disableMotion } from "@cloudscape-design/global-styles";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import axios, { AxiosRequestConfig } from "axios";
import React, { useEffect } from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { resetGpuPowerRouteAbsent } from "api/SystemHealthAPI";
import { HEALTH_PAGE_API_TIMEOUT } from "components/application-health/constants";
import { GpuPower } from "components/application-health/types";
import { createQueryClient } from "components/react-query";
import { Station } from "components/station/types";
import { APIList } from "config/Interface";
import { AppLayoutContext, AppLayoutProvider } from "./AppLayoutContext";
import Layout from "./Layout";

// useAuth, which the top bar calls, reads the auth context and cookies,
// which this harness does not provide.
const mockAuth = {
  authEnabled: false,
  signout: async (): Promise<void> => undefined,
};
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): typeof mockAuth => mockAuth,
}));

/* jsdom polyfills (test-only; Cloudscape's layout touches these). */
if (!window.matchMedia) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: (query: string): unknown => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: (): void => undefined,
      removeListener: (): void => undefined,
      addEventListener: (): void => undefined,
      removeEventListener: (): void => undefined,
      dispatchEvent: (): boolean => false,
    }),
  });
}
if (!(window as any).ResizeObserver) {
  (window as any).ResizeObserver = class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  };
}

const STATION: Station = {
  name: "a station",
  version: "1.0.0",
  webuxUrl: "",
  tenantId: "made-up-tenant",
  deviceId: "made-up-device",
  logoImage: "",
};

/** The interval of the layout's read. */
const READ_INTERVAL_MS = 20000;
/** After so long without a reader, react-query drops a query's state. */
const QUERY_DROPPED_AFTER_MS = 5 * 60 * 1000;

// A time as the station writes it, to the second: made from a number, so
// that no time of day stands in this file.
const SINCE = new Date(1_700_000_000_000).toISOString().replace(".000Z", "Z");

const ACTIVE: GpuPower = {
  runtime_status: "active",
  standstill_since: null,
  railgating: "0",
};
// A transition of the GPU's power that the station has not read long enough
// to call it a Standstill: an ordinary transition looks like this.
const IN_TRANSITION: GpuPower = {
  runtime_status: "suspending",
  standstill_since: null,
  railgating: "0",
};
const SUSPENDING: GpuPower = {
  runtime_status: "suspending",
  standstill_since: SINCE,
  railgating: "0",
};
const RESUMING: GpuPower = {
  runtime_status: "resuming",
  standstill_since: SINCE,
  railgating: "unknown",
};

/** The banner's words for a status, with the text of DD19 on the reboot. */
function bannerOf(status: string): string {
  return (
    `The GPU's power status has read ${status} since ${SINCE}. That is a ` +
    "power transition of the GPU that does not end, which a backend restart " +
    "does not end: reboot the device."
  );
}

const NOT_FOUND = { response: { status: 404, data: { detail: "Not Found" } } };

/** What a request to GET /system/gpu-power comes to. */
type Answer = (config?: AxiosRequestConfig) => Promise<{ data: unknown }>;

/** The route answers 200 with a reading. */
function answers(reading: GpuPower): Answer {
  return () => Promise.resolve({ data: reading });
}

/** The request fails, as axios rejects it. */
function failsWith(error: unknown): Answer {
  return () => Promise.reject(error);
}

/**
 * The request gets no answer. It ends only when the read cancels it, as
 * axios's own adapters reject a request whose token is cancelled.
 */
function neverEnds(): Answer {
  return (config) =>
    new Promise((_resolve, reject) => {
      config?.cancelToken?.promise.then(reject);
    });
}

/** What GET /system/gpu-power does in a case, from now on. */
let gpuPower: Answer;
let getSpy: jest.SpyInstance;
let queryClient: QueryClient;

/** How many requests have reached GET /system/gpu-power. */
function requests(): number {
  return getSpy.mock.calls.filter(([url]) => url === APIList.gpuPower).length;
}

// jsdom runs no CSS transition, so a notification that the layout takes away
// would stay in the document and wait for the end of its transition. Without
// motion Cloudscape takes it away at once.
beforeAll(() => {
  disableMotion(true);
});

afterAll(() => {
  disableMotion(false);
});

beforeEach(() => {
  resetGpuPowerRouteAbsent();
  jest.useFakeTimers();
  queryClient = createQueryClient();
  gpuPower = answers(ACTIVE);
  getSpy = jest.spyOn(axios, "get").mockImplementation(((
    url: string,
    config?: AxiosRequestConfig,
  ) => {
    if (url === APIList.gpuPower) {
      return gpuPower(config);
    }
    if (url === APIList.getStation) {
      return Promise.resolve({ data: STATION });
    }
    return Promise.reject(new Error(`a request that no case expects: ${url}`));
  }) as typeof axios.get);
});

afterEach(() => {
  jest.restoreAllMocks();
  jest.useRealTimers();
});

/** A page of the test's router. With `notify` it adds a notification of its own. */
function Page({ name, notify }: { name: string; notify?: string }): JSX.Element {
  const { addSuccess } = React.useContext(AppLayoutContext);
  useEffect(() => {
    if (notify) {
      addSuccess({ content: notify });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return <div data-testid="page">{name}</div>;
}

type Router = ReturnType<typeof createMemoryRouter>;

/** Render the layout in its provider, around two pages. */
function renderLayout(notify?: string): RenderResult & { router: Router } {
  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: (
          <AppLayoutProvider>
            <Layout />
          </AppLayoutProvider>
        ),
        children: [
          { index: true, element: <Page name="a page" notify={notify} /> },
          {
            path: "application-health",
            element: <Page name="the application-health page" />,
          },
        ],
      },
    ],
    { initialEntries: ["/"] },
  );
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...view, router };
}

/**
 * Let what is due now run, without moving the clock: the promises of a
 * read, react-query's notice of an answer, which is a task of its own, and
 * React's updates.
 */
async function settle(): Promise<void> {
  for (let round = 0; round < 5; round += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => {
      await Promise.resolve();
      jest.advanceTimersByTime(0);
    });
  }
}

/** Move the clock, and let what came due run. */
async function pass(milliseconds: number): Promise<void> {
  await act(async () => {
    jest.advanceTimersByTime(milliseconds);
    await Promise.resolve();
  });
  await settle();
}

/** The layout's notifications. */
function flashbar(): FlashbarWrapper {
  const wrapper = createWrapper(document.body).findFlashbar();
  if (!wrapper) {
    throw new Error("the layout shows no Flashbar");
  }
  return wrapper;
}

/**
 * The words of each notification that the layout shows, first to last. Of a
 * stack that is closed that is the one at its top.
 */
function notifications(): string[] {
  return flashbar()
    .findItems()
    .map((item) => item.findContent()?.getElement().textContent ?? "");
}

/** What the layout's query holds: undefined before a reading, and once its state is dropped. */
function reading(): unknown {
  return queryClient.getQueryData(["getGpuPower"]);
}

/** Whether a read of the layout's query is under way. */
function readUnderWay(): boolean {
  return queryClient.getQueryState(["getGpuPower"])?.fetchStatus === "fetching";
}

/** The error that ended the layout's last read, or null where an answer ended it. */
function readError(): unknown {
  return queryClient.getQueryState(["getGpuPower"])?.error ?? null;
}

/** The name of the page that the layout shows. */
function pageName(): string {
  return screen.getByTestId("page").textContent ?? "";
}

describe("the layout's banner of a Standstill", () => {
  it("names the status, since when and the reboot while the station reports a Standstill", async () => {
    gpuPower = answers(SUSPENDING);
    renderLayout();
    await settle();

    expect(notifications()).toEqual([bannerOf("suspending")]);
    // It is an error, and the operator cannot dismiss it.
    expect(flashbar().findItemsByType("error")).toHaveLength(1);
    expect(flashbar().findItems()[0].findDismissButton()).toBeNull();
    expect(pageName()).toBe("a page");
  });

  it("shows no banner outside a Standstill", async () => {
    gpuPower = answers(ACTIVE);
    renderLayout();
    await settle();

    expect(requests()).toBe(1);
    expect(notifications()).toEqual([]);
    expect(pageName()).toBe("a page");

    // A transition alone is none: the station says when one has become a Standstill.
    gpuPower = answers(IN_TRANSITION);
    await pass(READ_INTERVAL_MS);
    expect(requests()).toBe(2);
    expect(reading()).toEqual(IN_TRANSITION);
    expect(notifications()).toEqual([]);
  });

  it("shows the banner when a Standstill begins, with the status of each reading, and takes it away when the Standstill ends", async () => {
    gpuPower = answers(ACTIVE);
    renderLayout();
    await settle();
    expect(notifications()).toEqual([]);

    gpuPower = answers(SUSPENDING);
    await pass(READ_INTERVAL_MS);
    expect(notifications()).toEqual([bannerOf("suspending")]);

    gpuPower = answers(RESUMING);
    await pass(READ_INTERVAL_MS);
    expect(notifications()).toEqual([bannerOf("resuming")]);

    gpuPower = answers(ACTIVE);
    await pass(READ_INTERVAL_MS);
    expect(notifications()).toEqual([]);
  });

  it("stands first among a page's notifications, and stays on every page", async () => {
    gpuPower = answers(SUSPENDING);
    const { router } = renderLayout("a notification of the page");
    await settle();

    // Two notifications make a stack. Closed, it shows the one at its top.
    expect(notifications()).toEqual([bannerOf("suspending")]);
    act(() => {
      flashbar().findToggleButton()?.click();
    });
    await settle();
    expect(notifications()).toEqual([
      bannerOf("suspending"),
      "a notification of the page",
    ]);

    await act(async () => {
      await router.navigate("/application-health");
    });
    await settle();

    // The page's own notification goes with its page. The banner stays.
    expect(pageName()).toBe("the application-health page");
    expect(notifications()).toEqual([bannerOf("suspending")]);
  });
});

describe("the layout's read of GET /system/gpu-power", () => {
  it("reads the route when the layout opens and every 20 s after", async () => {
    renderLayout();
    await settle();
    expect(requests()).toBe(1);

    await pass(READ_INTERVAL_MS - 1);
    expect(requests()).toBe(1);
    await pass(1);
    expect(requests()).toBe(2);
    await pass(READ_INTERVAL_MS);
    expect(requests()).toBe(3);
  });

  it("does not read the route while the page is not visible", async () => {
    renderLayout();
    await settle();
    expect(requests()).toBe(1);

    // What the document says of the page, which react-query reads.
    const visibility = jest.spyOn(document, "visibilityState", "get");
    visibility.mockReturnValue("hidden");
    act(() => {
      window.dispatchEvent(new Event("visibilitychange"));
    });
    await pass(3 * READ_INTERVAL_MS);
    expect(requests()).toBe(1);

    visibility.mockReturnValue("visible");
    act(() => {
      window.dispatchEvent(new Event("visibilitychange"));
    });
    await pass(READ_INTERVAL_MS);
    expect(requests()).toBe(2);
  });

  describe("on a station that answers 404", () => {
    /** Render the layout against a route that is not there, up to its one request. */
    async function openOnAStationWithoutTheRoute(): Promise<RenderResult & { router: Router }> {
      gpuPower = failsWith(NOT_FOUND);
      const view = renderLayout();
      await settle();
      expect(requests()).toBe(1);
      expect(notifications()).toEqual([]);
      return view;
    }

    it("sends no request at the next ticks of the interval", async () => {
      await openOnAStationWithoutTheRoute();

      for (let tick = 0; tick < 3; tick += 1) {
        // eslint-disable-next-line no-await-in-loop
        await pass(READ_INTERVAL_MS);
      }
      expect(requests()).toBe(1);
      expect(notifications()).toEqual([]);
    });

    it("sends no request at a focus of the window", async () => {
      await openOnAStationWithoutTheRoute();

      act(() => {
        window.dispatchEvent(new Event("focus"));
      });
      await settle();
      expect(requests()).toBe(1);
    });

    it("sends no request at a return of the network", async () => {
      await openOnAStationWithoutTheRoute();

      act(() => {
        window.dispatchEvent(new Event("offline"));
        window.dispatchEvent(new Event("online"));
      });
      await settle();
      expect(requests()).toBe(1);
    });

    it("sends no request at a new mount of the layout", async () => {
      const first = await openOnAStationWithoutTheRoute();

      first.unmount();
      renderLayout();
      await settle();
      expect(pageName()).toBe("a page");
      expect(reading()).toBeNull();
      expect(requests()).toBe(1);
    });

    it("sends no request at a new mount after more than 5 minutes without a layout", async () => {
      const first = await openOnAStationWithoutTheRoute();

      first.unmount();
      expect(reading()).toBeNull();
      await pass(QUERY_DROPPED_AFTER_MS + 1000);
      // react-query has dropped the query's state, so the new mount reads anew.
      expect(reading()).toBeUndefined();

      renderLayout();
      await settle();
      expect(pageName()).toBe("a page");
      expect(reading()).toBeNull();
      expect(requests()).toBe(1);
    });

    it("sends no request after a queryClient.clear() and a render of the layout", async () => {
      const { router } = await openOnAStationWithoutTheRoute();

      // As the application does after it has saved or deleted something: it
      // drops the state of every query, and goes to another page.
      expect(reading()).toBeNull();
      act(() => {
        queryClient.clear();
      });
      expect(reading()).toBeUndefined();
      await act(async () => {
        await router.navigate("/application-health");
      });
      await settle();

      // The layout has read anew, and no request went out for it.
      expect(pageName()).toBe("the application-health page");
      expect(reading()).toBeNull();
      expect(requests()).toBe(1);

      await pass(READ_INTERVAL_MS);
      expect(requests()).toBe(1);
    });
  });

  it("repeats a read that failed in another way at the next 20 s, and not at once", async () => {
    const failures: unknown[] = [
      { response: { status: 500, data: {} } },
      // A request that got no answer at all.
      new Error("Network Error"),
    ];
    // react-query prints each failure of a read. These two are the case's own.
    const printError = console.error;
    jest.spyOn(console, "error").mockImplementation((...told: unknown[]) => {
      if (!failures.includes(told[0])) {
        printError(...told);
      }
    });

    gpuPower = failsWith(failures[0]);
    renderLayout();
    await settle();
    expect(requests()).toBe(1);
    expect(notifications()).toEqual([]);

    // react-query's own retries would come after 1 s, 2 s and 4 s.
    await pass(READ_INTERVAL_MS - 1);
    expect(requests()).toBe(1);

    gpuPower = failsWith(failures[1]);
    await pass(1);
    expect(requests()).toBe(2);
    await pass(READ_INTERVAL_MS - 1);
    expect(requests()).toBe(2);

    // The reads go on, so a Standstill shows once the station answers again.
    gpuPower = answers(SUSPENDING);
    await pass(1);
    expect(requests()).toBe(3);
    expect(notifications()).toEqual([bannerOf("suspending")]);
  });

  it("gives up a read that does not end after the time limit, shows meanwhile what it shows for a read that failed, and reads again at the next 20 s", async () => {
    const networkError = new Error("Network Error");
    // react-query prints each failure of a read. The reads that the time
    // limit ends, and the one failure that the case sets, are the case's own.
    const printError = console.error;
    jest.spyOn(console, "error").mockImplementation((...told: unknown[]) => {
      if (!axios.isCancel(told[0]) && told[0] !== networkError) {
        printError(...told);
      }
    });

    // Before any reading: no banner, as after a read that failed.
    gpuPower = neverEnds();
    renderLayout();
    await settle();
    expect(requests()).toBe(1);
    expect(readUnderWay()).toBe(true);
    expect(notifications()).toEqual([]);

    // The time limit is the one of the application-health page's reads.
    await pass(HEALTH_PAGE_API_TIMEOUT - 1);
    expect(readUnderWay()).toBe(true);
    await pass(1);
    expect(readUnderWay()).toBe(false);
    expect(axios.isCancel(readError())).toBe(true);
    expect(requests()).toBe(1);
    expect(notifications()).toEqual([]);

    // The next read goes out 20 s after the one that was given up. Without
    // the time limit the first would still be under way, and none would.
    gpuPower = answers(SUSPENDING);
    await pass(READ_INTERVAL_MS - 1);
    expect(requests()).toBe(1);
    await pass(1);
    expect(requests()).toBe(2);
    expect(readError()).toBeNull();
    expect(notifications()).toEqual([bannerOf("suspending")]);

    // After a reading: the layout keeps the reading, and the banner with it,
    // while a read does not end and once it is given up ...
    gpuPower = neverEnds();
    await pass(READ_INTERVAL_MS);
    expect(requests()).toBe(3);
    expect(readUnderWay()).toBe(true);
    expect(notifications()).toEqual([bannerOf("suspending")]);
    await pass(HEALTH_PAGE_API_TIMEOUT);
    expect(readUnderWay()).toBe(false);
    expect(axios.isCancel(readError())).toBe(true);
    expect(reading()).toEqual(SUSPENDING);
    expect(notifications()).toEqual([bannerOf("suspending")]);

    // ... as it keeps both after a read that failed.
    gpuPower = failsWith(networkError);
    await pass(READ_INTERVAL_MS);
    expect(requests()).toBe(4);
    expect(readError()).toBe(networkError);
    expect(reading()).toEqual(SUSPENDING);
    expect(notifications()).toEqual([bannerOf("suspending")]);

    // The reads go on, so the banner goes once the station reports no Standstill.
    gpuPower = answers(ACTIVE);
    await pass(READ_INTERVAL_MS);
    expect(requests()).toBe(5);
    expect(notifications()).toEqual([]);
  });
});
