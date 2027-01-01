/**
 * Single-inspection renderer (`/hmi/index.html`): what it shows of the API
 * target (`api/base.ts`) and which Session_Token its image URLs carry.
 *
 * Covered: the login form naming the LocalServer `host:port` the credentials
 * are posted to, the ignored-`?api=` notice, image URLs carrying `token=`
 * only for the origin that issued the stored session, and the header's
 * Sign out control, which shows while an unexpired session is stored for
 * the LocalServer in use.
 *
 * @vitest-environment jsdom
 */

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { resetApiBase, setApiBase } from "../api/base";
import type { Execution, Registration } from "../api/types";
import { initialState, reduce, type AppState } from "../app/machine";
import { saveSession } from "../auth/session";
import { selectImagePair } from "../logic/images";
import { deriveVerdict } from "../logic/verdict";
import { createRenderer } from "./render";

const STATION_A = "http://192.168.8.224:5000";
const STATION_B = "http://192.168.8.225:5000";

function registration(): Registration {
  return {
    registrationId: "reg-1",
    workflowId: "wf-1",
    name: "vlm-inspection",
    version: "1.0.0",
    status: "registered",
    registeredAt: 1_700_000_000,
  };
}

function execution(): Execution {
  return {
    executionId: "exec-1",
    registrationId: "reg-1",
    status: "completed",
    startedAt: 1_700_000_100,
    finishedAt: 1_700_000_110,
    failingNodeId: null,
    error: null,
    hasImageResults: true,
    captureId: "cap-1",
  };
}

/** A displayed completed run whose captured frame is the base output image. */
function displayedRunState(): AppState {
  const run = execution();
  let state = reduce(initialState("app"), {
    type: "registrations-loaded",
    registrations: [registration()],
  });
  state = reduce(state, { type: "registration-selected", registrationId: "reg-1" });
  state = reduce(state, { type: "executions-polled", executions: [run], verdicts: {} });
  return reduce(state, {
    type: "run-data-loaded",
    executionId: run.executionId,
    verdict: deriveVerdict(run, {}),
    images: selectImagePair([{ kind: "output", hasOverlay: false }]),
  });
}

function mount(): { root: HTMLElement; render: (state: AppState) => void } {
  document.body.replaceChildren();
  const root = document.createElement("div");
  document.body.append(root);
  const renderer = createRenderer(root, {
    onLoginSubmit: () => undefined,
    onSelectRegistration: () => undefined,
    onHistorySelect: () => undefined,
    onReturnToLive: () => undefined,
  });
  return { root, render: (state) => renderer.render(state) };
}

function one(scope: ParentNode, selector: string): HTMLElement {
  const found = scope.querySelector<HTMLElement>(selector);
  if (found === null) throw new Error(`no element matching ${selector}`);
  return found;
}

function visible(node: HTMLElement): boolean {
  return !node.classList.contains("hidden");
}

function capturedSrc(root: HTMLElement): URL {
  const src = one(root, 'img[alt="CAPTURED FRAME"]').getAttribute("src");
  if (src === null) throw new Error("the captured frame has no src");
  return new URL(src, location.href);
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  history.replaceState(null, "", "/");
  resetApiBase();
  localStorage.clear();
});

describe("login form target", () => {
  it("names the LocalServer host:port the credentials are posted to", () => {
    setApiBase(STATION_A);
    const { root, render } = mount();
    render(initialState("login"));

    const target = one(root, ".login-target");
    expect(visible(target)).toBe(true);
    expect(target.textContent).toBe("Signing in to 192.168.8.224:5000");
  });
});

describe("ignored ?api= notice", () => {
  it("names the rejected host and leaves the login form usable", () => {
    history.replaceState(null, "", "/hmi/index.html?api=https://other.example");
    resetApiBase();
    const { root, render } = mount();
    render(initialState("login"));

    const notice = one(root, ".api-notice");
    expect(visible(notice)).toBe(true);
    expect(notice.textContent).toContain('Ignored ?api= host "other.example"');
    expect(visible(one(root, ".login-screen"))).toBe(true);

    (one(notice, "button") as HTMLButtonElement).click();
    expect(visible(notice)).toBe(false);
  });
});

describe("image URLs and the session origin", () => {
  it("carry no token= when the stored session belongs to another origin", () => {
    saveSession({ token: "tok-A", expiresAt: 9e9, origin: STATION_A });
    setApiBase(STATION_B);
    const { root, render } = mount();
    render(displayedRunState());

    const src = capturedSrc(root);
    expect(src.origin).toBe(STATION_B);
    expect(src.pathname).toBe("/workflows/executions/exec-1/output-image");
    expect(src.searchParams.has("token")).toBe(false);
    expect(src.href).not.toContain("tok-A");
  });

  it("carry the token to the origin that issued it", () => {
    saveSession({ token: "tok-A", expiresAt: 9e9, origin: STATION_A });
    setApiBase(STATION_A);
    const { root, render } = mount();
    render(displayedRunState());

    expect(capturedSrc(root).searchParams.get("token")).toBe("tok-A");
  });
});

describe("sign-out control", () => {
  /** A renderer that counts the sign-outs it is asked for. */
  function mountCounting(): {
    root: HTMLElement;
    render: (state: AppState) => void;
    signOuts: () => number;
  } {
    document.body.replaceChildren();
    const root = document.createElement("div");
    document.body.append(root);
    let count = 0;
    const renderer = createRenderer(root, {
      onLoginSubmit: () => undefined,
      onSelectRegistration: () => undefined,
      onHistorySelect: () => undefined,
      onReturnToLive: () => undefined,
      onSignOut: () => {
        count += 1;
      },
    });
    return { root, render: (state) => renderer.render(state), signOuts: () => count };
  }

  function signOutButton(root: HTMLElement): HTMLButtonElement {
    return one(root, ".header .sign-out") as HTMLButtonElement;
  }

  it("is hidden while no session is stored", () => {
    const { root, render } = mountCounting();
    render(initialState("app"));

    expect(visible(signOutButton(root))).toBe(false);
  });

  it("shows in the header while a session is stored for the LocalServer in use", () => {
    saveSession({ token: "tok", expiresAt: 9e9 });
    const { root, render } = mountCounting();
    render(displayedRunState());

    const button = signOutButton(root);
    expect(visible(button)).toBe(true);
    expect(button.textContent).toBe("Sign out");
    expect(button.type).toBe("button");
    // After the connection badge, as the header's last item.
    expect(one(root, ".header").lastElementChild).toBe(button);
    expect(button.previousElementSibling).toBe(one(root, ".connection-badge"));
  });

  it("is hidden while the stored session belongs to another LocalServer", () => {
    saveSession({ token: "tok-A", expiresAt: 9e9, origin: STATION_A });
    setApiBase(STATION_B);
    const { root, render } = mountCounting();
    render(initialState("app"));

    expect(visible(signOutButton(root))).toBe(false);
  });

  it("is hidden while the stored session has expired", () => {
    saveSession({ token: "tok", expiresAt: Math.floor(Date.now() / 1000) - 1 });
    const { root, render } = mountCounting();
    render(initialState("app"));

    expect(visible(signOutButton(root))).toBe(false);
  });

  it("follows the stored session from one render to the next", () => {
    const { root, render } = mountCounting();
    render(initialState("app"));
    expect(visible(signOutButton(root))).toBe(false);

    saveSession({ token: "tok", expiresAt: 9e9 });
    render(initialState("app"));
    expect(visible(signOutButton(root))).toBe(true);

    localStorage.clear();
    render(initialState("app"));
    expect(visible(signOutButton(root))).toBe(false);
  });

  it("asks for the sign-out once for each click", () => {
    saveSession({ token: "tok", expiresAt: 9e9 });
    const { root, render, signOuts } = mountCounting();
    render(initialState("app"));

    signOutButton(root).click();
    expect(signOuts()).toBe(1);
    signOutButton(root).click();
    expect(signOuts()).toBe(2);
  });

  it("does nothing on a click when the page gave no sign-out", () => {
    saveSession({ token: "tok", expiresAt: 9e9 });
    const { root, render } = mount();
    render(initialState("app"));

    expect(() => signOutButton(root).click()).not.toThrow();
    expect(visible(signOutButton(root))).toBe(true);
  });
});
