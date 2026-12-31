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
 * The components take the token for a picture's, a video's or a download's
 * address from `useMediaToken`, which knows both sign-ins. `useAuth` knows
 * the token sign-in alone, so a component that took the token from it would
 * build an address without a token while the local login is on.
 *
 * This test reads the source of every component outside `components/auth`
 * and names each file that takes `token` from `useAuth()`.
 */
import * as fs from "fs";
import * as path from "path";

const AUTH_DIRECTORY = __dirname;
const COMPONENTS_DIRECTORY = path.resolve(__dirname, "..");

/** Every .ts and .tsx file under `directory` that is not a test and not under components/auth. */
function componentSources(directory: string): string[] {
  const found: string[] = [];
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const entryPath = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      if (entryPath !== AUTH_DIRECTORY) {
        found.push(...componentSources(entryPath));
      }
    } else if (/\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)) {
      found.push(entryPath);
    }
  }
  return found;
}

/** Whether the source reads `token` from what `useAuth()` returns. */
function takesTokenFromUseAuth(source: string): boolean {
  if (/useAuth\(\)\s*\.\s*token\b/.test(source)) {
    return true;
  }
  const destructuring = /\{([^{}]*)\}\s*=\s*useAuth\(\)/g;
  let match = destructuring.exec(source);
  while (match !== null) {
    const names = match[1].split(",").map((name) => name.split(":")[0].trim());
    if (names.includes("token")) {
      return true;
    }
    match = destructuring.exec(source);
  }
  return false;
}

describe("the token of a picture's or a download's address", () => {
  it("recognizes a source that takes the token from useAuth()", () => {
    expect(takesTokenFromUseAuth("const { token, authEnabled } = useAuth();")).toBe(true);
    expect(takesTokenFromUseAuth("const { authEnabled, token: bearer } = useAuth();")).toBe(true);
    expect(takesTokenFromUseAuth("const bearer = useAuth().token;")).toBe(true);
    expect(takesTokenFromUseAuth("const { signout, authEnabled } = useAuth();")).toBe(false);
    expect(takesTokenFromUseAuth("const mediaToken = useMediaToken();")).toBe(false);
  });

  it("is taken from useMediaToken by every component outside components/auth", () => {
    const sources = componentSources(COMPONENTS_DIRECTORY);
    // The components are there to be read: the directory was found.
    expect(sources.length).toBeGreaterThan(0);

    const takenFromUseAuth = sources
      .filter((file) => takesTokenFromUseAuth(fs.readFileSync(file, "utf8")))
      .map((file) => path.relative(COMPONENTS_DIRECTORY, file))
      .sort();

    expect(takenFromUseAuth).toEqual([]);
  });
});
