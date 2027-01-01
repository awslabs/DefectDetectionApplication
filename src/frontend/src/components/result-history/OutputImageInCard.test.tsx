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
 * The address of the picture in a result-history card, for each sign-in the
 * device web UI has. An `img` cannot send a header, so the address carries
 * the sign-in's token in its `token` parameter.
 */
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { LOCAL_SESSION_STORAGE_KEY } from "components/auth/localSession";
import { APIList } from "config/Interface";
import OutputImageInCard from "./OutputImageInCard";
import { HistoryResultPageType } from "./types";

// useAuth reads the auth context and cookies, which this harness does not
// provide. The tests switch the token sign-in on through this object.
const mockAuth = { token: "", authEnabled: false };
jest.mock("components/auth/authHook", () => ({
  __esModule: true,
  default: (): { token: string; authEnabled: boolean } => mockAuth,
}));

const WORKFLOW_ID = "wf-1";
const CAPTURE_ID = "cap-1";
const CAPTURE = APIList.getCapture
  .replace("{workflow_id}", WORKFLOW_ID)
  .replace("{capture_id}", CAPTURE_ID);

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

/** Render the card's picture and return its address. */
function pictureAddress(
  pageType: HistoryResultPageType = HistoryResultPageType.INFERENCE_RESULT,
): string | null {
  render(
    <MemoryRouter>
      <OutputImageInCard
        workflowId={WORKFLOW_ID}
        captureId={CAPTURE_ID}
        resultsList={[]}
        historyResultPageType={pageType}
      />
    </MemoryRouter>,
  );
  return screen.getByAltText("SourceImage").getAttribute("src");
}

beforeEach(() => {
  mockAuth.token = "";
  mockAuth.authEnabled = false;
  window.sessionStorage.clear();
});

describe("OutputImageInCard", () => {
  it("carries no token in the address while no sign-in is on", () => {
    expect(pictureAddress()).toBe(`${CAPTURE}/output-image`);
  });

  it("carries the token of the token sign-in while it is on", () => {
    mockAuth.authEnabled = true;
    mockAuth.token = "bearer token/with+signs";

    expect(pictureAddress()).toBe(
      `${CAPTURE}/output-image?token=bearer%20token%2Fwith%2Bsigns`,
    );
  });

  it("carries the session token of the local login", () => {
    storeLocalSession();

    expect(pictureAddress(HistoryResultPageType.CAPTURE_RESULT)).toBe(
      `${CAPTURE}/input-image?token=payload.signature`,
    );
  });
});
