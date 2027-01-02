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
 * Unit tests for the user menu of the top bar, for each sign-in the device
 * web UI has: none, the token sign-in, the local login, and both.
 *
 * `useAuth` is mocked, so the tests switch the token sign-in on through an
 * object and read its `signout`. The local session and the gate's `signOut`
 * come through LocalSessionContext, as LoginGate provides them. The menu
 * is read and opened with the Cloudscape test utilities.
 */
import { act, render } from "@testing-library/react";
import createWrapper, {
  ButtonDropdownWrapper,
  ElementWrapper,
} from "@cloudscape-design/components/test-utils/dom";
import { MemoryRouter } from "react-router-dom";
import {
  LocalSessionContext,
  LocalSessionContextValue,
} from "components/auth/LocalSessionContext";
import { LocalSession } from "components/auth/localSession";
import { Station } from "components/station/types";
import TopNav from "./TopNav";

// useAuth reads the auth context and cookies, which this harness does not
// provide. The tests switch the token sign-in on through this object.
const mockAuth = {
  authEnabled: false,
  signout: jest.fn<Promise<void>, []>(),
};
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): typeof mockAuth => mockAuth,
}));

/* jsdom polyfills (test-only; Cloudscape's top navigation touches these). */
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

const STATION: Station = {
  name: "a station",
  version: "1.0.0",
  webuxUrl: "",
  tenantId: "made-up-tenant",
  deviceId: "made-up-device",
  logoImage: "",
};

const SESSION: LocalSession = {
  token: "payload.signature",
  expiresAt: Math.floor(Date.now() / 1000) + 3600,
  role: "Operator",
  username: "made-up-login",
};

/** The order in which the two sign-outs were called. */
let calls: string[];
let gateSignOut: jest.Mock<Promise<void>, []>;

function renderTopNav(session: LocalSession | null): ElementWrapper<Element> {
  const value: LocalSessionContextValue = { session, signOut: gateSignOut };
  const { container } = render(
    <LocalSessionContext.Provider value={value}>
      <MemoryRouter>
        <TopNav station={STATION} />
      </MemoryRouter>
    </LocalSessionContext.Provider>,
  );
  return createWrapper(container);
}

/** The top bar's one utility as a menu, or null when it is the plain button. */
function userMenu(
  wrapper: ElementWrapper<Element>,
): ButtonDropdownWrapper | null {
  const utility = wrapper.findTopNavigation()!.findUtility(1);
  return utility === null ? null : utility.findMenuDropdownType();
}

/** Opens the menu and gives the texts of its items. */
async function openMenu(menu: ButtonDropdownWrapper): Promise<string[]> {
  await act(async () => {
    menu.openDropdown();
  });
  return menu
    .findItems()
    .map((item) => (item.getElement().textContent ?? "").trim());
}

/** Opens the menu and chooses "Sign out". */
async function chooseSignOut(wrapper: ElementWrapper<Element>): Promise<void> {
  const menu = userMenu(wrapper)!;
  expect(await openMenu(menu)).toEqual(["Sign out"]);
  await act(async () => {
    menu.findItemById("signout")!.click();
  });
}

beforeEach(() => {
  calls = [];
  mockAuth.authEnabled = false;
  mockAuth.signout = jest.fn<Promise<void>, []>(async () => {
    calls.push("token sign-in");
  });
  gateSignOut = jest.fn<Promise<void>, []>(async () => {
    calls.push("local login");
  });
});

describe("TopNav user menu: no sign-in", () => {
  it("is the plain button with the station's tenant, and has no menu", () => {
    const wrapper = renderTopNav(null);

    expect(wrapper.findTopNavigation()!.findUtilities()).toHaveLength(1);
    expect(userMenu(wrapper)).toBeNull();
    const button = wrapper.findTopNavigation()!.findUtility(1)!;
    expect(button.getElement().textContent).toContain(STATION.tenantId);
    expect(wrapper.getElement().textContent).not.toContain("Sign out");
  });
});

describe("TopNav user menu: local login", () => {
  it("offers Sign out, which runs the gate's signOut and not the token sign-in's", async () => {
    const wrapper = renderTopNav(SESSION);

    const menu = userMenu(wrapper);
    expect(menu).not.toBeNull();
    expect(menu!.getElement().textContent).toContain(STATION.tenantId);

    await chooseSignOut(wrapper);

    expect(gateSignOut).toHaveBeenCalledTimes(1);
    expect(mockAuth.signout).not.toHaveBeenCalled();
  });

  it("has exactly the one item", async () => {
    const wrapper = renderTopNav(SESSION);

    expect(await openMenu(userMenu(wrapper)!)).toEqual(["Sign out"]);
  });
});

describe("TopNav user menu: token sign-in", () => {
  it("offers Sign out, which runs the token sign-in's signout and not the gate's", async () => {
    mockAuth.authEnabled = true;
    const wrapper = renderTopNav(null);

    expect(userMenu(wrapper)).not.toBeNull();

    await chooseSignOut(wrapper);

    expect(mockAuth.signout).toHaveBeenCalledTimes(1);
    expect(gateSignOut).not.toHaveBeenCalled();
  });
});

describe("TopNav user menu: both sign-ins", () => {
  it("ends the local session first, then signs out of the token sign-in", async () => {
    mockAuth.authEnabled = true;
    const wrapper = renderTopNav(SESSION);

    await chooseSignOut(wrapper);

    expect(calls).toEqual(["local login", "token sign-in"]);
  });
});
