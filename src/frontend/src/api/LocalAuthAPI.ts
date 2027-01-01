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
import axios from "axios";
import { APIList } from "../config/Interface";

/** Response of the unauthenticated `GET /local-auth/status` endpoint. */
export interface LocalAuthStatusResponse {
  localLoginEnabled: boolean;
}

/**
 * Response of `POST /local-auth/login`.
 * `expiresAt` is an epoch timestamp in seconds (issuance + 12 h).
 */
export interface LocalLoginResponse {
  token: string;
  expiresAt: number;
  role: string;
  username: string;
}

/**
 * Fetch whether Local_Login is enabled on this device. Unauthenticated;
 * drives the LoginGate (design D8).
 */
export async function fetchLocalAuthStatus(): Promise<LocalAuthStatusResponse> {
  const { data } = await axios.get<LocalAuthStatusResponse>(
    APIList.getLocalAuthStatus,
  );
  return data;
}

/**
 * Authenticate against the Local_Credential_Cache.
 * Rejections: uniform 401 for any credential failure (Requirement 8.3),
 * 403 when local login is disabled (Requirement 9.5).
 */
export async function localLoginAPI(
  username: string,
  password: string,
): Promise<LocalLoginResponse> {
  const { data } = await axios.post<LocalLoginResponse>(
    APIList.postLocalAuthLogin,
    { username, password },
  );
  return data;
}

/**
 * How long the sign-out waits for the station's answer, in milliseconds.
 * The session ends in the browser after the answer or after this time, so
 * a station that does not answer delays the sign-out by this much at most.
 */
export const LOCAL_LOGOUT_TIMEOUT_MS = 10_000;

/**
 * End the local login session whose token is given, on the station
 * (`POST /local-auth/logout`, answer 204). The station refuses that token
 * from then on; other sessions of the account go on.
 *
 * The request names the session's token in its own `Authorization` header.
 * The default header carries the same token while local login is the only
 * sign-in, and the token sign-in's token while both sign-ins are on.
 */
export async function localLogoutAPI(token: string): Promise<void> {
  await axios.post(APIList.postLocalAuthLogout, undefined, {
    headers: { Authorization: `Bearer ${token}` },
    timeout: LOCAL_LOGOUT_TIMEOUT_MS,
  });
}
