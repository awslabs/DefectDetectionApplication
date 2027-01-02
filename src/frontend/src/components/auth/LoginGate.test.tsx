/*
 *
 * Copyright 2025 Amazon Web Services, Inc.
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
 * Unit tests for the sign-out of a local login session in the LoginGate.
 *
 * The gate gives its children the local session and a `signOut` through
 * LocalSessionContext. These tests render the gate around a child that
 * shows the session's account name and calls `signOut` on a click, and
 * read what the gate does: the one request to the station, the session it
 * drops in the browser (sessionStorage, the default `Authorization`
 * header, the cached answers), and what it shows afterwards, which follows
 * the station's status as at a page load.
 *
 * `api/LocalAuthAPI` is mocked at the module boundary, so no request leaves
 * the test. The stored session is put into `window.sessionStorage` the way
 * the gate stores it after a sign-in.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import axios from "axios";
import * as LocalAuthAPI from "api/LocalAuthAPI";
import LoginGate from "./LoginGate";
import { useLocalSession } from "./LocalSessionContext";
import { LOCAL_SESSION_STORAGE_KEY } from "./localSession";

jest.mock("api/LocalAuthAPI");

/* jsdom polyfills (test-only; Cloudscape's layout components touch these). */
if (!window.matchMedia) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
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

const statusMock = LocalAuthAPI.fetchLocalAuthStatus as jest.MockedFunction<
  typeof LocalAuthAPI.fetchLocalAuthStatus
>;
const logoutMock = LocalAuthAPI.localLogoutAPI as jest.MockedFunction<
  typeof LocalAuthAPI.localLogoutAPI
>;

const TOKEN = "payload.signature";
const ACCOUNT = "made-up-login";
const CACHED_ANSWER_KEY = ["getStation"];

function storeSession(): void {
  window.sessionStorage.setItem(
    LOCAL_SESSION_STORAGE_KEY,
    JSON.stringify({
      token: TOKEN,
      expiresAt: Math.floor(Date.now() / 1000) + 3600,
      role: "Operator",
      username: ACCOUNT,
    }),
  );
}

/** The app as the gate's child: who is signed in, and a control to sign out. */
function SignedInView(): JSX.Element {
  const { session, signOut } = useLocalSession();
  return (
    <div data-testid="app">
      <span data-testid="session-user">{session?.username ?? "none"}</span>
      <button
        onClick={(): void => {
          void signOut();
        }}
      >
        end session
      </button>
    </div>
  );
}

function renderGate(): QueryClient {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <LoginGate>
        <SignedInView />
      </LoginGate>
    </QueryClientProvider>,
  );
  return queryClient;
}

function signInForm(): HTMLElement | null {
  return screen.queryByLabelText("Username");
}

function defaultAuthorizationHeader(): unknown {
  return axios.defaults.headers.common["Authorization"];
}

function clickSignOut(): void {
  fireEvent.click(screen.getByText("end session"));
}

beforeEach(() => {
  window.sessionStorage.clear();
  delete axios.defaults.headers.common["Authorization"];
  statusMock.mockResolvedValue({ localLoginEnabled: true });
  logoutMock.mockResolvedValue(undefined);
});

afterEach(() => {
  window.sessionStorage.clear();
  delete axios.defaults.headers.common["Authorization"];
});

describe("LoginGate: the session it gives its children", () => {
  it("gives the stored session while local login is on", async () => {
    storeSession();
    renderGate();

    await screen.findByTestId("app");
    expect(screen.getByTestId("session-user").textContent).toBe(ACCOUNT);
    expect(defaultAuthorizationHeader()).toBe(`Bearer ${TOKEN}`);
    expect(signInForm()).toBeNull();
  });

  it("gives no session while local login is off, also with one stored", async () => {
    statusMock.mockResolvedValue({ localLoginEnabled: false });
    storeSession();
    renderGate();

    await screen.findByTestId("app");
    expect(screen.getByTestId("session-user").textContent).toBe("none");
    expect(signInForm()).toBeNull();
  });
});

describe("LoginGate: signOut with local login on", () => {
  it("asks the station once to end the session, drops it and shows the sign-in form", async () => {
    storeSession();
    renderGate();
    await screen.findByTestId("app");

    clickSignOut();

    await waitFor(() => expect(signInForm()).not.toBeNull());
    expect(logoutMock).toHaveBeenCalledTimes(1);
    expect(logoutMock).toHaveBeenCalledWith(TOKEN);
    expect(window.sessionStorage.getItem(LOCAL_SESSION_STORAGE_KEY)).toBeNull();
    expect(defaultAuthorizationHeader()).toBeUndefined();
    expect(screen.queryByTestId("app")).toBeNull();
  });

  it("drops the session and shows the form when the station's answer is an error", async () => {
    logoutMock.mockRejectedValue(new Error("Request failed with status code 500"));
    storeSession();
    renderGate();
    await screen.findByTestId("app");

    clickSignOut();

    await waitFor(() => expect(signInForm()).not.toBeNull());
    expect(logoutMock).toHaveBeenCalledTimes(1);
    expect(window.sessionStorage.getItem(LOCAL_SESSION_STORAGE_KEY)).toBeNull();
    expect(defaultAuthorizationHeader()).toBeUndefined();
    expect(screen.queryByTestId("app")).toBeNull();
  });

  it("drops the session when the station cannot be reached at all", async () => {
    logoutMock.mockRejectedValue(new Error("Network Error"));
    storeSession();
    renderGate();
    await screen.findByTestId("app");
    statusMock.mockRejectedValue(new Error("Network Error"));

    clickSignOut();

    // The status could not be asked again: the gate says so, as at a page
    // load, and the app is not shown.
    await screen.findByText("Unable to load login configuration");
    expect(window.sessionStorage.getItem(LOCAL_SESSION_STORAGE_KEY)).toBeNull();
    expect(defaultAuthorizationHeader()).toBeUndefined();
    expect(screen.queryByTestId("app")).toBeNull();
    expect(signInForm()).toBeNull();
  });

  it("drops the answers the app had cached", async () => {
    storeSession();
    const queryClient = renderGate();
    await screen.findByTestId("app");
    queryClient.setQueryData(CACHED_ANSWER_KEY, { name: "a station" });
    expect(queryClient.getQueryData(CACHED_ANSWER_KEY)).toBeDefined();

    clickSignOut();

    await waitFor(() => expect(signInForm()).not.toBeNull());
    expect(queryClient.getQueryData(CACHED_ANSWER_KEY)).toBeUndefined();
  });

  it("leaves a default Authorization header of the token sign-in in place", async () => {
    storeSession();
    renderGate();
    await screen.findByTestId("app");
    // The token sign-in sets the default header after the gate has let the
    // app in; the request that ends the local session names its own token.
    axios.defaults.headers.common["Authorization"] = "Bearer token-sign-in";

    clickSignOut();

    await waitFor(() => expect(signInForm()).not.toBeNull());
    expect(logoutMock).toHaveBeenCalledWith(TOKEN);
    expect(defaultAuthorizationHeader()).toBe("Bearer token-sign-in");
    expect(window.sessionStorage.getItem(LOCAL_SESSION_STORAGE_KEY)).toBeNull();
  });
});

describe("LoginGate: what shows after signOut follows the station's status", () => {
  it("asks the status once more, and shows the form while local login is on", async () => {
    storeSession();
    renderGate();
    await screen.findByTestId("app");
    expect(statusMock).toHaveBeenCalledTimes(1);

    clickSignOut();

    await waitFor(() => expect(signInForm()).not.toBeNull());
    expect(statusMock).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId("app")).toBeNull();
  });

  it("shows the app without a form when local login was turned off meanwhile", async () => {
    storeSession();
    renderGate();
    await screen.findByTestId("app");
    expect(screen.getByTestId("session-user").textContent).toBe(ACCOUNT);
    statusMock.mockResolvedValue({ localLoginEnabled: false });

    clickSignOut();

    await waitFor(() =>
      expect(screen.getByTestId("session-user").textContent).toBe("none"),
    );
    expect(statusMock).toHaveBeenCalledTimes(2);
    expect(logoutMock).toHaveBeenCalledTimes(1);
    expect(signInForm()).toBeNull();
    expect(window.sessionStorage.getItem(LOCAL_SESSION_STORAGE_KEY)).toBeNull();
    expect(defaultAuthorizationHeader()).toBeUndefined();
  });
});

describe("LoginGate: signOut without a local session", () => {
  it("does nothing while local login is off", async () => {
    statusMock.mockResolvedValue({ localLoginEnabled: false });
    const queryClient = renderGate();
    await screen.findByTestId("app");
    queryClient.setQueryData(CACHED_ANSWER_KEY, { name: "a station" });

    clickSignOut();
    // Give a request that should not be made the time to be made.
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(logoutMock).not.toHaveBeenCalled();
    expect(statusMock).toHaveBeenCalledTimes(1);
    expect(queryClient.getQueryData(CACHED_ANSWER_KEY)).toBeDefined();
    expect(screen.getByTestId("app")).toBeInTheDocument();
    expect(signInForm()).toBeNull();
  });
});
