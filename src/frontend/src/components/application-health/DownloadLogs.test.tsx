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
 * The address of the log archive that "Download full logs" opens, for each
 * sign-in the device web UI has. A download link cannot send a header, so
 * the address carries the sign-in's token in its `token` parameter.
 *
 * The snapshot request is mocked at the module boundary, and the link's
 * click is recorded in the place of a navigation, which jsdom does not do.
 */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import * as SnapshotAPI from "api/Snapshot";
import { LOCAL_SESSION_STORAGE_KEY } from "components/auth/localSession";
import { Connection } from "config/Interface";
import DownloadLogs from "./DownloadLogs";

jest.mock("api/Snapshot");

// useAuth reads the auth context and cookies, which this harness does not
// provide. The tests switch the token sign-in on through this object.
const mockAuth = { token: "", authEnabled: false };
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): { token: string; authEnabled: boolean } => mockAuth,
}));

const ARCHIVE_PATH = "snapshot/dda-logs.tar.gz";
const ARCHIVE = `${Connection.ENDPOINT}/${ARCHIVE_PATH}`;

/** Keep a local login's session in sessionStorage, as the page does. */
function storeLocalSession(): void {
  window.sessionStorage.setItem(
    LOCAL_SESSION_STORAGE_KEY,
    JSON.stringify({
      token: "payload.signature",
      expiresAt: Math.floor(Date.now() / 1000) + 3600,
      role: "Operator",
      username: "made-up-login",
    }),
  );
}

const originalCreateElement = document.createElement.bind(document);
let clickedHrefs: string[];

/** Press "Download full logs" and return the address the download link opened. */
async function downloadAddress(): Promise<string> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    logger: { log: () => undefined, warn: () => undefined, error: () => undefined },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <DownloadLogs />
    </QueryClientProvider>,
  );
  userEvent.click(screen.getByRole("button", { name: "Download full logs" }));
  await waitFor(() => expect(clickedHrefs).toHaveLength(1));
  return clickedHrefs[0];
}

beforeEach(() => {
  mockAuth.token = "";
  mockAuth.authEnabled = false;
  window.sessionStorage.clear();
  clickedHrefs = [];
  (SnapshotAPI.snapshot as jest.Mock).mockResolvedValue(ARCHIVE_PATH);
  jest.spyOn(document, "createElement").mockImplementation(((tagName: string) => {
    const element = originalCreateElement(tagName);
    if (tagName === "a") {
      element.click = (): void => {
        clickedHrefs.push((element as HTMLAnchorElement).href);
      };
    }
    return element;
  }) as typeof document.createElement);
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("DownloadLogs", () => {
  it("carries no token in the address while no sign-in is on", async () => {
    expect(await downloadAddress()).toBe(ARCHIVE);
  });

  it("carries the token of the token sign-in while it is on", async () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "bearer token/with+signs";

    expect(await downloadAddress()).toBe(
      `${ARCHIVE}?token=bearer%20token%2Fwith%2Bsigns`,
    );
  });

  it("carries the session token of the local login", async () => {
    storeLocalSession();

    expect(await downloadAddress()).toBe(`${ARCHIVE}?token=payload.signature`);
  });
});
