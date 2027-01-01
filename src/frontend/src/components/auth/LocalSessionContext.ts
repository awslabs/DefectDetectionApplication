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
import { createContext, useContext } from "react";
import { LocalSession } from "./localSession";

/**
 * What the LoginGate gives the app about the local login.
 *
 * `session` is the local session the gate holds while local login is on,
 * and null otherwise: with local login off, and for a component that is
 * rendered outside the gate.
 *
 * `signOut` ends that session: it asks the station to end it, drops it in
 * the browser whatever the station answers, and lets the gate show what
 * the station's status calls for, as at a page load. Without a session it
 * does nothing.
 */
export interface LocalSessionContextValue {
  session: LocalSession | null;
  signOut: () => Promise<void>;
}

export const LocalSessionContext = createContext<LocalSessionContextValue>({
  session: null,
  signOut: async () => {},
});

export function useLocalSession(): LocalSessionContextValue {
  return useContext(LocalSessionContext);
}
