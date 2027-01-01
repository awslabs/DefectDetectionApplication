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
 * The address of a captured image's picture in the "Last 12 captured images"
 * cards, for each sign-in the device web UI has. An `img` cannot send a
 * header, so the address carries the sign-in's token in its `token`
 * parameter.
 *
 * The list of results is mocked at the module boundary.
 */
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import * as InferenceResultAPI from "api/InferenceResultAPI";
import { LOCAL_SESSION_STORAGE_KEY } from "components/auth/localSession";
import { APIList } from "config/Interface";
import CapturedCards from "./CapturedCards";

jest.mock("api/InferenceResultAPI");

// useAuth reads the auth context and cookies, which this harness does not
// provide. The tests switch the token sign-in on through this object.
const mockAuth = { token: "", authEnabled: false };
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): { token: string; authEnabled: boolean } => mockAuth,
}));

const WORKFLOW_ID = "wf-1";
const CAPTURE_ID = "cap-1";
const IMAGE_FILE_PATH = "/aws_dda/image-capture/wf-1/capture-1700000000000.jpg";
const INPUT_IMAGE = `${APIList.getCapture
  .replace("{workflow_id}", WORKFLOW_ID)
  .replace("{capture_id}", CAPTURE_ID)}/input-image`;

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

/** Render the cards and return the address of the one captured image's picture. */
async function pictureAddress(): Promise<string | null> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    logger: { log: () => undefined, warn: () => undefined, error: () => undefined },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <CapturedCards captureResultsHref="/capture-results/wf-1" workflowId={WORKFLOW_ID} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const picture = await screen.findByAltText(IMAGE_FILE_PATH);
  return picture.getAttribute("src");
}

beforeEach(() => {
  mockAuth.token = "";
  mockAuth.authEnabled = false;
  window.sessionStorage.clear();
  (InferenceResultAPI.listWorkflowResults as jest.Mock).mockResolvedValue({
    total: 1,
    page: 1,
    size: 12,
    results: [
      { captureId: CAPTURE_ID, workflowId: WORKFLOW_ID, inputImageFilePath: IMAGE_FILE_PATH },
    ],
  });
});

describe("CapturedCards", () => {
  it("carries no token in the address while no sign-in is on", async () => {
    expect(await pictureAddress()).toBe(INPUT_IMAGE);
  });

  it("carries the token of the token sign-in while it is on", async () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "bearer token/with+signs";

    expect(await pictureAddress()).toBe(
      `${INPUT_IMAGE}?token=bearer%20token%2Fwith%2Bsigns`,
    );
  });

  it("carries the session token of the local login", async () => {
    storeLocalSession();

    expect(await pictureAddress()).toBe(`${INPUT_IMAGE}?token=payload.signature`);
  });
});
