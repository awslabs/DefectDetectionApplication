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
 * The request that ends a local login session on the station
 * (`localLogoutAPI`): its address, its method, its empty body, the
 * credential it carries, and how long it waits.
 *
 * The request goes through axios itself with an adapter in the place of the
 * network, so the headers the tests read are the ones axios would send,
 * after it has merged the request's own headers with the default ones.
 */
import axios, { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import { APIList, Connection } from "config/Interface";
import { LOCAL_LOGOUT_TIMEOUT_MS, localLogoutAPI } from "./LocalAuthAPI";

const TOKEN = "payload.signature";

const originalAdapter = axios.defaults.adapter;
let requests: InternalAxiosRequestConfig[];

beforeEach(() => {
  requests = [];
  const adapter: AxiosAdapter = async (config) => {
    requests.push(config);
    return {
      data: "",
      status: 204,
      statusText: "No Content",
      headers: {},
      config,
    };
  };
  axios.defaults.adapter = adapter;
  delete axios.defaults.headers.common["Authorization"];
});

afterEach(() => {
  axios.defaults.adapter = originalAdapter;
  delete axios.defaults.headers.common["Authorization"];
});

describe("localLogoutAPI", () => {
  it("posts once to the station's logout address, without a body", async () => {
    await expect(localLogoutAPI(TOKEN)).resolves.toBeUndefined();

    expect(requests).toHaveLength(1);
    expect(requests[0].method).toBe("post");
    expect(requests[0].url).toBe(`${Connection.ENDPOINT}/local-auth/logout`);
    expect(requests[0].url).toBe(APIList.postLocalAuthLogout);
    expect(requests[0].data).toBeUndefined();
  });

  it("carries the session's token as its bearer credential", async () => {
    await localLogoutAPI(TOKEN);

    expect(requests[0].headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
  });

  it("carries the session's token also while the default header holds another", async () => {
    // With both sign-ins on, the token sign-in sets the default header
    // after the local login has set it.
    axios.defaults.headers.common["Authorization"] = "Bearer token-sign-in";

    await localLogoutAPI(TOKEN);

    expect(requests[0].headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
    expect(axios.defaults.headers.common["Authorization"]).toBe(
      "Bearer token-sign-in",
    );
  });

  it("waits ten seconds at most for the station's answer", async () => {
    await localLogoutAPI(TOKEN);

    expect(requests[0].timeout).toBe(LOCAL_LOGOUT_TIMEOUT_MS);
    expect(LOCAL_LOGOUT_TIMEOUT_MS).toBe(10_000);
  });

  it("passes a failure on to its caller", async () => {
    const failure = new Error("Network Error");
    axios.defaults.adapter = async (): Promise<never> => {
      throw failure;
    };

    await expect(localLogoutAPI(TOKEN)).rejects.toBe(failure);
  });
});
