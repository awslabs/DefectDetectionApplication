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
 *
 * One case holds the function's timeout, under Jest's clock: a request that
 * gets no answer is cancelled once the timeout has passed.
 */
import axios, { AxiosRequestConfig } from "axios";
import { GpuPower } from "components/application-health/types";
import { APIList, Connection } from "config/Interface";
import { getGpuPower, resetGpuPowerRouteAbsent } from "./SystemHealthAPI";

const READING: GpuPower = {
  runtime_status: "active",
  standstill_since: null,
  railgating: "0",
};

const NOT_FOUND = { response: { status: 404, data: { detail: "Not Found" } } };

/** A timeout of a case, in milliseconds. */
const TIMEOUT_MS = 5000;

/** Let the promises that are due run, without moving the clock. */
async function settle(): Promise<void> {
  for (let turn = 0; turn < 10; turn += 1) {
    // eslint-disable-next-line no-await-in-loop
    await Promise.resolve();
  }
}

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
    // Beside the address the call names the token by which the function can
    // cancel it, and nothing else.
    expect(getSpy).toHaveBeenCalledTimes(1);
    const [address, config, ...more] = getSpy.mock.calls[0];
    expect(address).toBe(APIList.gpuPower);
    expect(Object.keys(config)).toEqual(["cancelToken"]);
    expect(config.cancelToken).toBeInstanceOf(axios.CancelToken);
    expect(more).toEqual([]);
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

  it("cancels a request that has not ended after the timeout, and the next call sends a request", async () => {
    jest.useFakeTimers();
    try {
      // The request gets no answer. It ends when its token is cancelled, as
      // axios's own adapters reject a request whose token is cancelled.
      getSpy.mockImplementation(
        (_url: string, config?: AxiosRequestConfig) =>
          new Promise((_resolve, reject) => {
            config?.cancelToken?.promise.then(reject);
          }),
      );
      let outcome = "pending";
      const read = getGpuPower(TIMEOUT_MS).then(
        () => {
          outcome = "resolved";
        },
        (error: unknown) => {
          outcome = axios.isCancel(error) ? "cancelled" : "rejected";
        },
      );

      jest.advanceTimersByTime(TIMEOUT_MS - 1);
      await settle();
      expect(outcome).toBe("pending");

      jest.advanceTimersByTime(1);
      await read;
      expect(outcome).toBe("cancelled");
      expect(getSpy).toHaveBeenCalledTimes(1);

      // It was no 404: the flag is unset, and the next call sends a request.
      getSpy.mockResolvedValue({ data: READING });
      await expect(getGpuPower(TIMEOUT_MS)).resolves.toEqual(READING);
      expect(getSpy).toHaveBeenCalledTimes(2);
    } finally {
      jest.useRealTimers();
    }
  });
});
