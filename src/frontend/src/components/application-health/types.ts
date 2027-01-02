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
export interface SystemHealth {
  cpuUsagePercent: number;
  memoryUsagePercent: number;
  diskTotalSize: string;
  diskUsedSize: string;
  diskUsagePercent: number;
  cudaVersion: string;
  tensorRTVersion: string;
  opencvVersion: string;
  localServerVersion: string;
}

/**
 * What GET /system/gpu-power answers: the last reading of the GPU's power
 * status (rainier-vl-engine-support, design DD19).
 */
export interface GpuPower {
  /** What the GPU's power/runtime_status read last, or "unknown". */
  runtime_status: string;
  /**
   * Null outside a Standstill. During one, the time in UTC at which it
   * began, as the station writes it: ISO 8601 to the second, with a Z. A
   * Standstill is a power transition of the GPU that does not end.
   */
  standstill_since: string | null;
  /** What the Railgating switch read last: "0", "1" or "unknown". */
  railgating: string;
}
export interface Snapshot {
  archivePath: string;
}

export interface GreengrassComponent {
  componentName: string;
  version: string;
  state: string;
}
