/*
 *
 * Copyright 2027 Amazon Web Services, Inc.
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
 * getGpuPower() of api/SystemHealthAPI (rainier-vl-engine-support, design
 * DD19 and section 7): the reading of GET /system/gpu-power, and what the
 * function does on a station whose backend has no such route.
 *
 * axios's `get` is replaced, so a case counts the requests that the
 * function sends. Each case begins with the module's flag unset: the first
 * because nothing has set it yet, and the others because they set it back.
 */
import axios from "axios";
import { GpuPower } from "components/application-health/types";
import { APIList, Connection } from "config/Interface";
import { getGpuPower, resetGpuPowerRouteAbsent } from "./SystemHealthAPI";

const READING: GpuPower = {
  runtime_status: "active",
  standstill_since: null,
  railgating: "0",
};

const NOT_FOUND = { response: { status: 404, data: { detail: "Not Found" } } };

let getSpy: jest.SpyInstance;

beforeEach(() => {
  getSpy = jest.spyOn(axios, "get");
});

afterEach(() => {
  getSpy.mockRestore();
});

// This case stands first, before anything has called
// resetGpuPowerRouteAbsent(): it holds what the module is like when the
// application has just loaded it.
it("getGpuPower() sends a request at its first call after the module is loaded", async () => {
  getSpy.mockResolvedValue({ data: READING });
  await expect(getGpuPower()).resolves.toEqual(READING);
  expect(getSpy).toHaveBeenCalledTimes(1);
});

describe("getGpuPower()", () => {
  beforeEach(() => {
    resetGpuPowerRouteAbsent();
  });

  it("reads the route of the GPU's power status", async () => {
    getSpy.mockResolvedValue({ data: READING });
    await getGpuPower();
    expect(APIList.gpuPower).toBe(`${Connection.ENDPOINT}/system/gpu-power`);
    expect(getSpy.mock.calls).toEqual([[APIList.gpuPower]]);
  });

  it("gives the reading of a 200, and asks again at each call", async () => {
    getSpy.mockResolvedValue({ data: READING });
    await expect(getGpuPower()).resolves.toEqual(READING);
    const standstill = { ...READING, runtime_status: "suspending" };
    getSpy.mockResolvedValue({ data: standstill });
    await expect(getGpuPower()).resolves.toEqual(standstill);
    expect(getSpy).toHaveBeenCalledTimes(2);
  });

  it("gives null at a 404, and null without a request at every later call", async () => {
    getSpy.mockRejectedValue(NOT_FOUND);
    await expect(getGpuPower()).resolves.toBeNull();
    expect(getSpy).toHaveBeenCalledTimes(1);

    // Whatever the station would answer now: nothing is asked of it.
    getSpy.mockResolvedValue({ data: READING });
    await expect(getGpuPower()).resolves.toBeNull();
    getSpy.mockRejectedValue(new Error("Network Error"));
    await expect(getGpuPower()).resolves.toBeNull();
    await expect(getGpuPower()).resolves.toBeNull();
    expect(getSpy).toHaveBeenCalledTimes(1);
  });

  it("rejects at a failure of another kind, and the next call sends a request", async () => {
    const failure = { response: { status: 500, data: { message: "boom" } } };
    getSpy.mockRejectedValue(failure);
    await expect(getGpuPower()).rejects.toBe(failure);
    expect(getSpy).toHaveBeenCalledTimes(1);

    // A request that got no answer at all has no `response`.
    getSpy.mockRejectedValue(new Error("Network Error"));
    await expect(getGpuPower()).rejects.toThrow("Network Error");
    expect(getSpy).toHaveBeenCalledTimes(2);

    getSpy.mockResolvedValue({ data: READING });
    await expect(getGpuPower()).resolves.toEqual(READING);
    expect(getSpy).toHaveBeenCalledTimes(3);
  });

  it("sends a request again once resetGpuPowerRouteAbsent() has set the flag back", async () => {
    getSpy.mockRejectedValue(NOT_FOUND);
    await expect(getGpuPower()).resolves.toBeNull();
    await expect(getGpuPower()).resolves.toBeNull();
    expect(getSpy).toHaveBeenCalledTimes(1);

    resetGpuPowerRouteAbsent();
    getSpy.mockResolvedValue({ data: READING });
    await expect(getGpuPower()).resolves.toEqual(READING);
    expect(getSpy).toHaveBeenCalledTimes(2);
  });
});
