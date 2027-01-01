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

import useAuth from "./authHook";
import { loadStoredSession } from "./localSession";

/**
 * The token for the address of a picture, a video or a download.
 *
 * An `img`, a `video` and a download link load their address without the
 * `Authorization` header that the API calls send, so the device API reads
 * the credential of such an address from its `token` query parameter.
 *
 * It is the token of whichever sign-in is on: the token sign-in's token
 * while that is on (an empty string until the token is validated), else the
 * token of the local login's stored session. With no sign-in it is
 * `undefined`, and the address carries no `token` parameter.
 */
export default function useMediaToken(): string | undefined {
  const { token, authEnabled } = useAuth();
  return authEnabled ? token : loadStoredSession()?.token;
}
