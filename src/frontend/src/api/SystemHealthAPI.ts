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
import axios, { AxiosResponse } from "axios";
import { APIList } from "../config/Interface";
import { GpuPower, SystemHealth } from "components/application-health/types";


export async function getSystemHealth(timeout?: number): Promise<SystemHealth | null> {
  /**
   * This API can be stuck at pending forever after server restart. Cancel the API call after timeout.
   * Since we call this API repeatedly with useQuery, we don't need to retry the cancelled call.
   */
  const source = axios.CancelToken.source();
  let response: AxiosResponse<SystemHealth, any> | void;
  if (timeout !== undefined && timeout > 0) {
    setTimeout(() => source.cancel(), timeout);
  }
  const endpoint = APIList.systemHealth;
  response = await axios.get<SystemHealth>(endpoint, { cancelToken: source.token });
  if (response?.data !== undefined) {
    return response.data;
  }
  return null;
}

/**
 * Whether GET /system/gpu-power has answered 404 since the application was
 * loaded. Only a station of a Rainier-VL target has the route, and the
 * backend of every other station answers 404 on its path.
 *
 * The flag lasts as long as this module, which is until the application is
 * loaded again. The state of the query that reads the route cannot hold the
 * 404 in its place: the application's calls of queryClient.clear() drop the
 * state of every query, and the reads would begin again after each of them.
 */
let gpuPowerRouteAbsent = false;

/**
 * The GPU's power status (rainier-vl-engine-support, design DD19), or null
 * on a station that has no such route.
 *
 * At an answer of 404 the function returns null, and from then on it
 * returns null without a request, so such a station answers one request for
 * each load of the application, whatever calls the function after it. A
 * request that fails in any other way rejects and leaves the next call to
 * send a request.
 *
 * With a timeout, a request that has not ended after so many milliseconds
 * is cancelled, as getSystemHealth() cancels its own. It then rejects as a
 * request that failed in another way, and the flag stays unset.
 */
export async function getGpuPower(timeout?: number): Promise<GpuPower | null> {
  if (gpuPowerRouteAbsent) {
    return null;
  }
  // The query that calls this function sends no request while one is
  // pending, so a request that never ended would stop its reads until the
  // application is loaded again.
  const source = axios.CancelToken.source();
  if (timeout !== undefined && timeout > 0) {
    setTimeout(() => source.cancel(), timeout);
  }
  try {
    const { data } = await axios.get<GpuPower>(APIList.gpuPower, { cancelToken: source.token });
    return data;
  } catch (error: any) {
    if (error?.response?.status === 404) {
      gpuPowerRouteAbsent = true;
      return null;
    }
    throw error;
  }
}

/**
 * For the tests alone: lets getGpuPower() send a request again after a 404.
 * No code of the application calls it.
 */
export function resetGpuPowerRouteAbsent(): void {
  gpuPowerRouteAbsent = false;
}
