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
 * Unit tests for useMediaToken: the token that the address of a picture, a
 * video or a download carries, for each sign-in the device web UI has.
 *
 * `useAuth` reads the auth context and cookies, which this harness does not
 * provide, so it is mocked with an object the tests change. The local
 * login's session is read from `sessionStorage`, as the page keeps it.
 */
import { renderHook } from "@testing-library/react";

import { LOCAL_SESSION_STORAGE_KEY } from "./localSession";
import useMediaToken from "./useMediaToken";

const mockAuth = { token: "", authEnabled: false };
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): { token: string; authEnabled: boolean } => mockAuth,
}));

/** Keep a local session in sessionStorage that ends `secondsFromNow` from now. */
function storeLocalSession(token: string, secondsFromNow: number): void {
  window.sessionStorage.setItem(
    LOCAL_SESSION_STORAGE_KEY,
    JSON.stringify({
      token,
      expiresAt: Math.floor(Date.now() / 1000) + secondsFromNow,
      role: "Operator",
      username: "made-up-login",
    }),
  );
}

function mediaToken(): string | undefined {
  return renderHook(() => useMediaToken()).result.current;
}

beforeEach(() => {
  mockAuth.token = "";
  mockAuth.authEnabled = false;
  window.sessionStorage.clear();
});

describe("useMediaToken", () => {
  it("gives no token while no sign-in is on", () => {
    expect(mediaToken()).toBeUndefined();
  });

  it("gives the token of the token sign-in while it is on", () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "bearer token/with+signs";

    expect(mediaToken()).toBe("bearer token/with+signs");
  });

  it("gives the empty token of the token sign-in while it is on and has none yet", () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "";

    expect(mediaToken()).toBe("");
  });

  it("gives the session token of the local login while a session is stored", () => {
    storeLocalSession("payload.signature", 3600);

    expect(mediaToken()).toBe("payload.signature");
  });

  it("gives the token of the token sign-in when a local session is stored too", () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "bearer-token";
    storeLocalSession("payload.signature", 3600);

    expect(mediaToken()).toBe("bearer-token");
  });

  it("gives no token when the stored local session has ended", () => {
    storeLocalSession("payload.signature", -1);

    expect(mediaToken()).toBeUndefined();
  });

  it("does not use a token it was given while the token sign-in is off", () => {
    mockAuth.authEnabled = false;
    mockAuth.token = "left-over";

    expect(mediaToken()).toBeUndefined();
  });
});
