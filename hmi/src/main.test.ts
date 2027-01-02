/**
 * Sign-out wiring of the single-inspection entry point (`/hmi/index.html`).
 *
 * `main.ts` starts the page when it is imported. So each case stores what
 * the page should find, puts a scripted LocalServer in the place of `fetch`,
 * and then imports the module afresh. Everything else is real: the client,
 * the session store, the reducer, the poller and the renderer. What is
 * asserted is the wiring: which requests a click on Sign out makes, what is
 * left in storage, and what the operator sees.
 *
 * @vitest-environment jsdom
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SESSION_STORAGE_KEY } from "./auth/session";

// --------------------------------------------------------------------------
// Scripted LocalServer
// --------------------------------------------------------------------------

interface RecordedRequest {
  url: string;
  method: string;
  authorization: string | null;
}

const STATUS = "/local-auth/status";
const LOGIN = "/local-auth/login";
const LOGOUT = "/local-auth/logout";
const REGISTRATIONS = "/workflows/registrations";
/** The recent runs of the one registered workflow, polled every 2 seconds. */
const EXECUTIONS = "/workflows/registrations/reg-1/executions?limit=10";

const requests: RecordedRequest[] = [];
/** What `GET /local-auth/status` reports. */
let localLoginEnabled = true;
/** The answer of `POST /local-auth/logout`: an HTTP status, or a network failure. */
let logoutAnswer: number | "network-error" = 204;
/** An `expiresAt` (epoch seconds) an hour ahead of the clock. */
let expiresAt = 0;

function jsonResponse(status: number, body: unknown = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function scriptedFetch(): typeof fetch {
  return async (input, init) => {
    const url = String(input);
    requests.push({
      url,
      method: init?.method ?? "GET",
      authorization: new Headers(init?.headers).get("Authorization"),
    });
    if (url === STATUS) return jsonResponse(200, { localLoginEnabled });
    if (url === LOGIN) return jsonResponse(200, { token: "tok-1", expiresAt });
    if (url === REGISTRATIONS) {
      return jsonResponse(200, [
        {
          registrationId: "reg-1",
          workflowId: "wf-1",
          name: "a workflow",
          version: "1.0.0",
          status: "registered",
          registeredAt: 1_699_999_000,
        },
      ]);
    }
    if (url === EXECUTIONS) return jsonResponse(200, []);
    if (url === LOGOUT) {
      if (logoutAnswer === "network-error") throw new TypeError("fetch failed");
      return logoutAnswer === 204
        ? new Response(null, { status: 204 })
        : jsonResponse(logoutAnswer, { detail: "no" });
    }
    return jsonResponse(404);
  };
}

function urls(): string[] {
  return requests.map((request) => request.url);
}

function requestsTo(url: string): RecordedRequest[] {
  return requests.filter((request) => request.url === url);
}

// --------------------------------------------------------------------------
// Harness
// --------------------------------------------------------------------------

/** Lets every pending promise (and the 0 ms timer edge) settle. */
async function settle(): Promise<void> {
  await vi.advanceTimersByTimeAsync(0);
  await vi.advanceTimersByTimeAsync(0);
}

/** Stores a session for this page's own LocalServer, as a login does. */
function storeSession(token: string): void {
  localStorage.setItem(
    SESSION_STORAGE_KEY,
    JSON.stringify({ token, expiresAt, origin: location.origin }),
  );
}

/** Loads the page: a fresh `#app` root and a fresh import of the entry. */
async function loadPage(): Promise<HTMLElement> {
  document.body.replaceChildren();
  const root = document.createElement("div");
  root.id = "app";
  document.body.append(root);
  vi.resetModules();
  await import("./main");
  await settle();
  return root;
}

function one(scope: ParentNode, selector: string): HTMLElement {
  const found = scope.querySelector<HTMLElement>(selector);
  if (found === null) throw new Error(`no element matching ${selector}`);
  return found;
}

function visible(node: HTMLElement): boolean {
  return !node.classList.contains("hidden");
}

function signOutButton(root: HTMLElement): HTMLButtonElement {
  return one(root, ".header .sign-out") as HTMLButtonElement;
}

beforeEach(() => {
  vi.useFakeTimers();
  expiresAt = Math.floor(Date.now() / 1000) + 3_600;
  requests.length = 0;
  localLoginEnabled = true;
  logoutAnswer = 204;
  localStorage.clear();
  vi.stubGlobal("fetch", scriptedFetch());
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  vi.useRealTimers();
});

describe("single-inspection entry: Sign out", () => {
  it("shows no Sign out control on a device with local login disabled", async () => {
    localLoginEnabled = false;
    const root = await loadPage();

    expect(visible(one(root, ".kiosk"))).toBe(true);
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(visible(signOutButton(root))).toBe(false);
    expect(requestsTo(LOGOUT)).toHaveLength(0);
  });

  it("shows no Sign out control for an expired session stored before local login was disabled", async () => {
    expiresAt = Math.floor(Date.now() / 1000) - 1;
    storeSession("expired-token");
    localLoginEnabled = false;
    const root = await loadPage();

    // The status probe decided it, and the app is entered without a form.
    expect(urls()[0]).toBe(STATUS);
    expect(visible(one(root, ".kiosk"))).toBe(true);
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(visible(signOutButton(root))).toBe(false);
    expect(requestsTo(LOGOUT)).toHaveLength(0);
  });

  it("shows Sign out for an unexpired session stored before local login was disabled, until it expires", async () => {
    // Unexpired at the page load, expired 3 seconds later.
    expiresAt = Math.floor(Date.now() / 1000) + 3;
    storeSession("stored-token");
    localLoginEnabled = false;
    const root = await loadPage();

    // The page resumed from the stored session without asking the status,
    // so it does not know that local login is disabled.
    expect(urls()).not.toContain(STATUS);
    expect(visible(one(root, ".kiosk"))).toBe(true);
    expect(visible(signOutButton(root))).toBe(true);

    // The first render after the session's expiry hides the control, and
    // the app stays as it is.
    await vi.advanceTimersByTimeAsync(6_000);
    expect(visible(signOutButton(root))).toBe(false);
    expect(visible(one(root, ".kiosk"))).toBe(true);
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(requestsTo(LOGOUT)).toHaveLength(0);
  });

  it("ends the session on the LocalServer and returns to the login form", async () => {
    storeSession("stored-token");
    const root = await loadPage();
    expect(visible(one(root, ".kiosk"))).toBe(true);
    expect(visible(signOutButton(root))).toBe(true);
    requests.length = 0;

    signOutButton(root).click();
    await settle();

    // One request ends the session, with the session's own token; the
    // startup decision then asks the status, as at a page load.
    expect(requests).toEqual([
      { url: LOGOUT, method: "POST", authorization: "Bearer stored-token" },
      { url: STATUS, method: "GET", authorization: null },
    ]);
    expect(localStorage.getItem(SESSION_STORAGE_KEY)).toBeNull();
    expect(visible(one(root, ".login-screen"))).toBe(true);
    expect(visible(one(root, ".kiosk"))).toBe(false);
    expect(one(root, ".login-error").textContent).toBe("");
  });

  it("stops polling once signed out", async () => {
    storeSession("stored-token");
    const root = await loadPage();
    // Signed in, the page polls the workflow's runs.
    requests.length = 0;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(requestsTo(EXECUTIONS).length).toBeGreaterThan(0);

    signOutButton(root).click();
    await settle();
    requests.length = 0;
    await vi.advanceTimersByTimeAsync(10_000);

    expect(requests).toHaveLength(0);
  });

  it.each([
    ["HTTP 404 (a LocalServer without the route)", 404 as const],
    ["a network failure", "network-error" as const],
  ])("signs out all the same on %s", async (_name, answer) => {
    logoutAnswer = answer;
    storeSession("stored-token");
    const root = await loadPage();

    signOutButton(root).click();
    await settle();

    expect(requestsTo(LOGOUT)).toHaveLength(1);
    expect(requestsTo(LOGIN)).toHaveLength(0);
    expect(localStorage.getItem(SESSION_STORAGE_KEY)).toBeNull();
    expect(visible(one(root, ".login-screen"))).toBe(true);
  });

  it("enters the app without a session when local login was turned off meanwhile", async () => {
    storeSession("stored-token");
    const root = await loadPage();
    requests.length = 0;
    localLoginEnabled = false;

    signOutButton(root).click();
    await settle();

    expect(urls().slice(0, 2)).toEqual([LOGOUT, STATUS]);
    expect(localStorage.getItem(SESSION_STORAGE_KEY)).toBeNull();
    // The status probe decided it: no form, and the app is entered with no
    // credentials and no Sign out control.
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(visible(one(root, ".kiosk"))).toBe(true);
    expect(visible(signOutButton(root))).toBe(false);
    expect(urls()).toContain(REGISTRATIONS);
    for (const request of requests.filter((r) => r.url !== LOGOUT)) {
      expect(request.authorization).toBeNull();
    }
  });
});
