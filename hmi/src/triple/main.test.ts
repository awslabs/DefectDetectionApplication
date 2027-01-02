/**
 * Auth wiring unit tests for the Triple_HMI entry point (task 11.4).
 *
 * These drive `startTripleApp` end to end against a scripted LocalServer: the
 * real `api/client.ts` and `auth/session.ts` (both reused unchanged), the real
 * reducer, and the real renderer, with only `fetch` and the per-panel image
 * loader substituted. What is asserted is therefore the wiring itself — which
 * requests the entry makes, what it stores, and what the operator sees.
 *
 * Covered: a successful login storing the Session_Token and attaching it as a
 * bearer credential to the subsequent authenticated requests (1.2); the three
 * login failure messages — local login disabled (1.6), credentials rejected
 * (1.7), and LocalServer unreachable (1.9) — each leaving nothing stored and
 * the form displayed; the startup `GET /local-auth/status` reporting local
 * login disabled entering the app with no form at all (1.8); a stored
 * unexpired Session_Token resuming without prompting for credentials (1.5);
 * and the header's Sign out control ending the session and running the
 * startup decision again.
 *
 * @vitest-environment jsdom
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { resetApiBase } from "../api/base";
import { configureApiClient, resetApiClient } from "../api/client";
import {
  localAuthStatusUrl,
  registrationExecutionsUrl,
  registrationsUrl,
  loginUrl,
  logoutUrl,
} from "../api/routes";
import type { Registration } from "../api/types";
import {
  SESSION_STORAGE_KEY,
  clearRetainedCredentials,
  saveSession,
} from "../auth/session";
import {
  LOCAL_AUTH_STATUS_URL,
  startTripleApp,
  type TripleApp,
} from "./main";
import { TRIPLE_MESSAGES } from "./render";

const NAME = "blue-plate-detection-guided-inspection";
const NOW_MS = 1_700_000_000_000;

/**
 * An `expiresAt` (epoch seconds) an hour ahead of the *clock the startup
 * session decision reads* — `Date.now()`, not the injected event clock — so a
 * stored session counts as unexpired. Set per test in `beforeEach`.
 */
let expiresAt = 0;
/** An `expiresAt` already in the past for the same clock. */
let expiredAt = 0;

// --------------------------------------------------------------------------
// Scripted LocalServer
// --------------------------------------------------------------------------

interface RecordedRequest {
  url: string;
  method: string;
  authorization: string | null;
  body: string | null;
}

/** What the scripted server answers for the two auth routes. */
interface Script {
  /** `GET /local-auth/status` body, or a network failure. */
  status: { localLoginEnabled: boolean } | "network-error";
  /** `POST /local-auth/login` outcome. */
  login:
    | { ok: true; token: string }
    | { ok: false; httpStatus: number }
    | "network-error";
  /** `POST /local-auth/logout` answer: an HTTP status, or a network failure. */
  logout: number | "network-error";
}

function jsonResponse(status: number, body: unknown = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function registration(): Registration {
  return {
    registrationId: "reg-1",
    workflowId: "wf-1",
    name: NAME,
    version: "1.0.0",
    status: "registered",
    registeredAt: 1_699_999_000,
  };
}

const requests: RecordedRequest[] = [];
let script: Script;

/** Routes every request of the startup sequence; unknown routes are 404s. */
function scriptedFetch(): typeof fetch {
  return async (input, init) => {
    const url = String(input);
    const headers = new Headers(init?.headers);
    requests.push({
      url,
      method: init?.method ?? "GET",
      authorization: headers.get("Authorization"),
      body: typeof init?.body === "string" ? init.body : null,
    });

    if (url === localAuthStatusUrl()) {
      if (script.status === "network-error") throw new TypeError("fetch failed");
      return jsonResponse(200, script.status);
    }
    if (url === loginUrl()) {
      if (script.login === "network-error") throw new TypeError("fetch failed");
      return script.login.ok
        ? jsonResponse(200, { token: script.login.token, expiresAt })
        : jsonResponse(script.login.httpStatus, { detail: "no" });
    }
    if (url === registrationsUrl()) {
      return jsonResponse(200, [registration()]);
    }
    if (url === registrationExecutionsUrl("reg-1", 10)) {
      return jsonResponse(200, []);
    }
    if (url === logoutUrl()) {
      if (script.logout === "network-error") throw new TypeError("fetch failed");
      return script.logout === 204
        ? new Response(null, { status: 204 })
        : jsonResponse(script.logout, { detail: "no" });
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

let app: TripleApp | null = null;

/** Starts the app on a fresh root, with images and the clock neutralized. */
function start(): { app: TripleApp; root: HTMLElement } {
  document.body.replaceChildren();
  const root = document.createElement("div");
  root.id = "app";
  document.body.append(root);
  const started = startTripleApp({
    root,
    search: "",
    buildTimeWorkflowName: NAME,
    now: () => NOW_MS,
    // The panels' own loading is task 10.2's concern and is covered by
    // render.test.ts; here it would only arm timers.
    loadImage: () => undefined,
  });
  app = started;
  return { app: started, root };
}

/** Lets every pending promise (and the 0 ms timer edge) settle. */
async function settle(): Promise<void> {
  await vi.advanceTimersByTimeAsync(0);
  await vi.advanceTimersByTimeAsync(0);
}

function one(scope: ParentNode, selector: string): HTMLElement {
  const found = scope.querySelector<HTMLElement>(selector);
  if (found === null) throw new Error(`no element matching ${selector}`);
  return found;
}

function visible(node: HTMLElement): boolean {
  return !node.classList.contains("hidden");
}

/** Fills and submits the rendered login form (Requirement 1.2). */
function submitLogin(root: HTMLElement, username: string, password: string): void {
  const form = one(root, "form.login-box") as HTMLFormElement;
  const user = one(form, 'input[name="username"]') as HTMLInputElement;
  const pass = one(form, 'input[name="password"]') as HTMLInputElement;
  user.value = username;
  pass.value = password;
  form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
}

function storedSession(): string | null {
  return localStorage.getItem(SESSION_STORAGE_KEY);
}

beforeEach(() => {
  vi.useFakeTimers();
  expiresAt = Math.floor(Date.now() / 1000) + 3_600;
  expiredAt = Math.floor(Date.now() / 1000) - 1;
  requests.length = 0;
  localStorage.clear();
  clearRetainedCredentials();
  script = {
    status: { localLoginEnabled: true },
    login: { ok: true, token: "tok-1" },
    logout: 204,
  };
  // Storage stays the jsdom default, so the client and the startup session
  // decision read the same store.
  configureApiClient({ fetchFn: scriptedFetch() });
});

afterEach(() => {
  app?.stop();
  app = null;
  resetApiClient();
  clearRetainedCredentials();
  localStorage.clear();
  history.replaceState(null, "", "/");
  resetApiBase();
  vi.useRealTimers();
});

describe("startTripleApp login wiring", () => {
  it("stores the Session_Token and attaches it as a bearer credential (1.2)", async () => {
    const { app: started, root } = start();
    await started.ready;
    await settle();

    // Local login is enabled and nothing is stored, so the form is shown.
    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
    expect(visible(one(root, ".triple-kiosk"))).toBe(false);
    expect(urls()).toEqual([LOCAL_AUTH_STATUS_URL]);

    submitLogin(root, "operator", "secret");
    await settle();

    // The token and its expiry are persisted together (1.2), bound to the
    // LocalServer that issued them (here the page's own origin).
    expect(storedSession()).toBe(
      JSON.stringify({ token: "tok-1", expiresAt, origin: location.origin }),
    );
    expect(JSON.parse(requestsTo(loginUrl())[0]!.body!)).toEqual({
      username: "operator",
      password: "secret",
    });

    // The app is entered and every authenticated non-image request that
    // followed carries the bearer header (1.2).
    expect(started.getState().auth.screen).toBe("app");
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(visible(one(root, ".triple-kiosk"))).toBe(true);

    const authenticated = requests.filter(
      (request) =>
        request.url !== loginUrl() && request.url !== LOCAL_AUTH_STATUS_URL,
    );
    expect(authenticated.length).toBeGreaterThan(0);
    expect(urls()).toContain(registrationsUrl());
    for (const request of authenticated) {
      expect(request.authorization).toBe("Bearer tok-1");
    }
    expect(one(root, ".login-error").textContent).toBe("");
  });

  it("reports that local login is disabled on HTTP 403 (1.6)", async () => {
    script.login = { ok: false, httpStatus: 403 };
    const { app: started, root } = start();
    await started.ready;
    await settle();

    submitLogin(root, "operator", "secret");
    await settle();

    expect(one(root, ".login-error").textContent).toBe(TRIPLE_MESSAGES.loginDisabled);
    // Nothing stored, form still displayed for re-entry.
    expect(storedSession()).toBeNull();
    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
    expect(urls()).not.toContain(registrationsUrl());
  });

  it("reports rejected credentials on HTTP 401 and keeps the form (1.7)", async () => {
    script.login = { ok: false, httpStatus: 401 };
    const { app: started, root } = start();
    await started.ready;
    await settle();

    submitLogin(root, "operator", "wrong");
    await settle();

    expect(one(root, ".login-error").textContent).toBe(TRIPLE_MESSAGES.loginRejected);
    expect(storedSession()).toBeNull();
    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
    // Exactly one login attempt: the login route is outside the 401 re-login
    // interception, so a rejection is not retried.
    expect(requestsTo(loginUrl())).toHaveLength(1);

    // A second attempt with good credentials still works from the same form.
    script.login = { ok: true, token: "tok-2" };
    submitLogin(root, "operator", "secret");
    await settle();
    expect(started.getState().auth.screen).toBe("app");
    expect(storedSession()).toContain("tok-2");
  });

  it("reports the LocalServer as unreachable on a network failure (1.9)", async () => {
    script.login = "network-error";
    const { app: started, root } = start();
    await started.ready;
    await settle();

    submitLogin(root, "operator", "secret");
    await settle();

    expect(one(root, ".login-error").textContent).toBe(
      TRIPLE_MESSAGES.loginUnreachable,
    );
    expect(storedSession()).toBeNull();
    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
  });
});

describe("startTripleApp startup decisions", () => {
  it("presents no login form when the device reports local login disabled (1.8)", async () => {
    script.status = { localLoginEnabled: false };
    const { app: started, root } = start();
    await started.ready;
    await settle();

    // The status probe decided it; no credentials were ever submitted.
    expect(urls()[0]).toBe(LOCAL_AUTH_STATUS_URL);
    expect(requestsTo(loginUrl())).toHaveLength(0);
    expect(storedSession()).toBeNull();

    expect(started.getState().auth.screen).toBe("app");
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(visible(one(root, ".triple-kiosk"))).toBe(true);
    // The app was entered for real: registrations were fetched and bound
    // without any Session_Token (2.1).
    expect(urls()).toContain(registrationsUrl());
    expect(requestsTo(registrationsUrl())[0]!.authorization).toBeNull();
    expect(started.getState().binding.state).toBe("bound");
  });

  it("keeps the login form when the status probe cannot be reached", async () => {
    script.status = "network-error";
    const { app: started, root } = start();
    await started.ready;
    await settle();

    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
    expect(requestsTo(loginUrl())).toHaveLength(0);
    expect(urls()).not.toContain(registrationsUrl());
  });

  it("resumes from a stored unexpired Session_Token without prompting (1.5)", async () => {
    saveSession({ token: "stored-token", expiresAt });
    const { app: started, root } = start();
    await started.ready;
    await settle();

    // No form, and neither auth route was touched.
    expect(started.getState().auth.screen).toBe("app");
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(visible(one(root, ".triple-kiosk"))).toBe(true);
    expect(urls()).not.toContain(LOCAL_AUTH_STATUS_URL);
    expect(requestsTo(loginUrl())).toHaveLength(0);

    // The stored token is what the resumed session authenticates with (1.2).
    expect(urls()[0]).toBe(registrationsUrl());
    for (const request of requests) {
      expect(request.authorization).toBe("Bearer stored-token");
    }
    expect(storedSession()).toContain("stored-token");
  });

  it("presents the login form for a stored expired Session_Token (1.1)", async () => {
    saveSession({ token: "expired", expiresAt: expiredAt });
    const { app: started, root } = start();
    await started.ready;
    await settle();

    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
    expect(urls()).toEqual([LOCAL_AUTH_STATUS_URL]);
  });
});

describe("startTripleApp sign-out", () => {
  function signOutButton(root: HTMLElement): HTMLButtonElement {
    return one(root, ".header .sign-out") as HTMLButtonElement;
  }

  /** Starts the app resumed from a stored session, and forgets the requests so far. */
  async function startSignedIn(): Promise<{ app: TripleApp; root: HTMLElement }> {
    saveSession({ token: "stored-token", expiresAt });
    const started = start();
    await started.app.ready;
    await settle();
    expect(started.app.getState().auth.screen).toBe("app");
    requests.length = 0;
    return started;
  }

  it("shows no Sign out control on a device with local login disabled", async () => {
    script.status = { localLoginEnabled: false };
    const { app: started, root } = start();
    await started.ready;
    await settle();

    expect(started.getState().auth.screen).toBe("app");
    expect(visible(signOutButton(root))).toBe(false);
    expect(requestsTo(logoutUrl())).toHaveLength(0);
  });

  it("shows no Sign out control for an expired session stored before local login was disabled", async () => {
    saveSession({ token: "expired", expiresAt: expiredAt });
    script.status = { localLoginEnabled: false };
    const { app: started, root } = start();
    await started.ready;
    await settle();

    // The status probe decided it, and the app is entered without a form.
    expect(urls()[0]).toBe(LOCAL_AUTH_STATUS_URL);
    expect(started.getState().auth.screen).toBe("app");
    expect(visible(one(root, ".triple-kiosk"))).toBe(true);
    expect(visible(signOutButton(root))).toBe(false);
    expect(requestsTo(logoutUrl())).toHaveLength(0);
  });

  it("shows Sign out for an unexpired session stored before local login was disabled, until it expires", async () => {
    // Unexpired at the page load, expired 3 seconds later.
    saveSession({
      token: "stored-token",
      expiresAt: Math.floor(Date.now() / 1000) + 3,
    });
    script.status = { localLoginEnabled: false };
    const { app: started, root } = start();
    await started.ready;
    await settle();

    // The page resumed from the stored session without asking the status,
    // so it does not know that local login is disabled.
    expect(urls()).not.toContain(LOCAL_AUTH_STATUS_URL);
    expect(started.getState().auth.screen).toBe("app");
    expect(visible(signOutButton(root))).toBe(true);

    // The first render after the session's expiry hides the control, and
    // the app stays as it is.
    await vi.advanceTimersByTimeAsync(6_000);
    expect(visible(signOutButton(root))).toBe(false);
    expect(started.getState().auth.screen).toBe("app");
    expect(visible(one(root, ".triple-kiosk"))).toBe(true);
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(requestsTo(logoutUrl())).toHaveLength(0);
  });

  it("ends the session on the LocalServer and returns to the login form", async () => {
    const { app: started, root } = await startSignedIn();
    expect(visible(signOutButton(root))).toBe(true);

    signOutButton(root).click();
    await settle();

    // One request ends the session, with the session's own token.
    expect(requestsTo(logoutUrl())).toEqual([
      {
        url: logoutUrl(),
        method: "POST",
        authorization: "Bearer stored-token",
        body: null,
      },
    ]);
    expect(storedSession()).toBeNull();

    // The startup decision ran again: local login is on, so the form stays.
    expect(urls()).toEqual([logoutUrl(), LOCAL_AUTH_STATUS_URL]);
    expect(requestsTo(LOCAL_AUTH_STATUS_URL)[0]!.authorization).toBeNull();
    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
    expect(visible(one(root, ".triple-kiosk"))).toBe(false);
    expect(one(root, ".login-error").textContent).toBe("");
  });

  it("stops polling once signed out", async () => {
    const { root } = await startSignedIn();

    signOutButton(root).click();
    await settle();
    requests.length = 0;
    await vi.advanceTimersByTimeAsync(10_000);

    expect(requests).toHaveLength(0);
  });

  it("signs in again from the form after a sign-out", async () => {
    const { app: started, root } = await startSignedIn();
    signOutButton(root).click();
    await settle();
    requests.length = 0;

    submitLogin(root, "made-up-login", "made-up-0000");
    await settle();

    expect(started.getState().auth.screen).toBe("app");
    expect(storedSession()).toContain("tok-1");
    expect(visible(signOutButton(root))).toBe(true);
    const authenticated = requests.filter((request) => request.url !== loginUrl());
    expect(authenticated.length).toBeGreaterThan(0);
    for (const request of authenticated) {
      expect(request.authorization).toBe("Bearer tok-1");
    }
  });

  it.each([
    ["HTTP 404 (a LocalServer without the route)", 404 as const],
    ["HTTP 401 (the session had ended already)", 401 as const],
    ["HTTP 500", 500 as const],
    ["a network failure", "network-error" as const],
  ])("signs out all the same on %s", async (_name, answer) => {
    script.logout = answer;
    const { app: started, root } = await startSignedIn();

    signOutButton(root).click();
    await settle();

    expect(requestsTo(logoutUrl())).toHaveLength(1);
    expect(requestsTo(loginUrl())).toHaveLength(0);
    expect(storedSession()).toBeNull();
    expect(started.getState().auth.screen).toBe("login");
    expect(visible(one(root, ".login-screen"))).toBe(true);
  });

  it("does not sign in again with the password of the last login", async () => {
    // Sign in through the form, so the credentials are kept in memory for
    // the single re-login.
    const { app: started, root } = start();
    await started.ready;
    await settle();
    submitLogin(root, "made-up-login", "made-up-0000");
    await settle();
    expect(started.getState().auth.screen).toBe("app");
    requests.length = 0;

    signOutButton(root).click();
    await settle();
    await vi.advanceTimersByTimeAsync(10_000);

    expect(requestsTo(loginUrl())).toHaveLength(0);
    expect(storedSession()).toBeNull();
    expect(started.getState().auth.screen).toBe("login");
  });

  it("enters the app without a session when local login was turned off meanwhile", async () => {
    const { app: started, root } = await startSignedIn();
    script.status = { localLoginEnabled: false };

    signOutButton(root).click();
    await settle();

    expect(requestsTo(logoutUrl())).toHaveLength(1);
    expect(storedSession()).toBeNull();
    // The status probe decided it, as at a page load: no form, and the app
    // is entered with no credentials.
    expect(urls().slice(0, 2)).toEqual([logoutUrl(), LOCAL_AUTH_STATUS_URL]);
    expect(started.getState().auth.screen).toBe("app");
    expect(visible(one(root, ".login-screen"))).toBe(false);
    expect(visible(one(root, ".triple-kiosk"))).toBe(true);
    expect(visible(signOutButton(root))).toBe(false);
    const afterSignOut = requests.filter((request) => request.url !== logoutUrl());
    expect(urls()).toContain(registrationsUrl());
    for (const request of afterSignOut) {
      expect(request.authorization).toBeNull();
    }
  });
});

describe("startTripleApp API origin binding", () => {
  const STATION = "http://192.168.8.224:5000";

  /** Opens the kiosk page with `search` as its query string, as a link would. */
  function openWithQuery(search: string): void {
    history.replaceState(null, "", `/hmi/triple.html${search}`);
    resetApiBase();
  }

  /** This jsdom page's own host:port. */
  function pageAddress(): string {
    return `${location.hostname}:${location.port || "80"}`;
  }

  it("does not send a session another LocalServer issued, and names the form's target", async () => {
    saveSession({ token: "station-token", expiresAt, origin: STATION });
    const { app: started, root } = start();
    await started.ready;
    await settle();

    // Signed out for this origin: the login form, not a resume.
    expect(started.getState().auth.screen).toBe("login");
    expect(urls()).toEqual([LOCAL_AUTH_STATUS_URL]);
    expect(requests[0]!.authorization).toBeNull();
    expect(one(root, ".login-target-address").textContent).toBe(pageAddress());
    // The other LocalServer's session is left alone.
    expect(storedSession()).toContain("station-token");
  });

  it("follows ?api= to a station on the plant network, signed out there until the operator signs in", async () => {
    saveSession({ token: "page-token", expiresAt, origin: location.origin });
    openWithQuery(`?api=${STATION}`);
    const { app: started, root } = start();
    await started.ready;
    await settle();

    expect(started.getState().auth.screen).toBe("login");
    expect(urls()).toEqual([`${STATION}/local-auth/status`]);
    expect(requests[0]!.authorization).toBeNull();
    // The form says where the credentials would go; nothing was ignored.
    expect(one(root, ".login-target-address").textContent).toBe("192.168.8.224:5000");
    expect(visible(one(root, ".api-notice"))).toBe(false);

    submitLogin(root, "operator", "secret");
    await settle();

    expect(requestsTo(`${STATION}/local-auth/login`)).toHaveLength(1);
    expect(JSON.parse(storedSession()!)).toEqual({ token: "tok-1", expiresAt, origin: STATION });
    const authenticated = requests.filter((request) =>
      request.url.startsWith(`${STATION}/workflows/`),
    );
    expect(authenticated.length).toBeGreaterThan(0);
    for (const request of authenticated) {
      expect(request.authorization).toBe("Bearer tok-1");
    }
    // The page origin's token never went to the station.
    expect(requests.some((request) => request.authorization === "Bearer page-token")).toBe(false);
  });

  it("ignores a ?api= host outside the policy: notice shown, the page's own session resumes", async () => {
    saveSession({ token: "page-token", expiresAt, origin: location.origin });
    openWithQuery("?api=https://other.example");
    const { app: started, root } = start();
    await started.ready;
    await settle();

    // Fell back to same-origin, where the stored session is valid.
    expect(started.getState().auth.screen).toBe("app");
    expect(urls()[0]).toBe(registrationsUrl());
    expect(requests.some((request) => request.url.includes("other.example"))).toBe(false);
    for (const request of requests) {
      expect(request.authorization).toBe("Bearer page-token");
    }
    const notice = one(root, ".api-notice");
    expect(visible(notice)).toBe(true);
    expect(notice.textContent).toContain('Ignored ?api= host "other.example"');
  });
});
