/**
 * Framework-free auth controller (testable without a DOM). `AuthProvider` exposes it to React
 * through `useSyncExternalStore`.
 *
 * States: `loading` (before the key is known: neutral screen, nothing sensitive), `anonymous`
 * (login screen) and `authenticated`. The key itself never appears in the state.
 */

import {
  type KeyCheck,
  checkAdminKey,
  clearAdminKey,
  getAdminKey,
  setAdminKey,
  setUnauthorizedHandler,
} from "@/lib/api";
import { loadConfig } from "@/lib/config";

export type AuthStatus = "loading" | "anonymous" | "authenticated";

export interface AuthState {
  status: AuthStatus;
  /** Message shown on the login screen (session ended, key refused by the API). */
  notice?: string;
}

export type LoginResult = { ok: true } | { ok: false; message: string };

export const EMPTY_KEY_MESSAGE = "Saisissez la clé d'administration.";
export const SESSION_ENDED_MESSAGE =
  "L'API a refusé la clé d'administration : reconnectez-vous.";

export interface AuthDeps {
  validate: (key: string) => Promise<KeyCheck>;
}

async function defaultValidate(key: string): Promise<KeyCheck> {
  const { apiBaseUrl } = await loadConfig();
  return checkAdminKey(apiBaseUrl, key);
}

export interface AuthController {
  getState: () => AuthState;
  subscribe: (listener: () => void) => () => void;
  /** Restores the key from sessionStorage (call once, on mount). */
  init: () => void;
  login: (key: string) => Promise<LoginResult>;
  logout: (notice?: string) => void;
  /** Detaches the 401 handler. */
  dispose: () => void;
}

export function createAuthController(deps: AuthDeps = { validate: defaultValidate }): AuthController {
  let state: AuthState = { status: "loading" };
  const listeners = new Set<() => void>();

  const set = (next: AuthState) => {
    state = next;
    for (const listener of listeners) listener();
  };

  const logout = (notice?: string) => {
    clearAdminKey();
    set(notice ? { status: "anonymous", notice } : { status: "anonymous" });
  };

  return {
    getState: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    init() {
      // Any 401 on a request that carried the key ends the session.
      setUnauthorizedHandler(() => {
        if (state.status === "authenticated") logout(SESSION_ENDED_MESSAGE);
      });
      set({ status: getAdminKey() ? "authenticated" : "anonymous" });
    },
    async login(rawKey) {
      const key = rawKey.trim();
      if (!key) return { ok: false, message: EMPTY_KEY_MESSAGE };
      const check = await deps.validate(key);
      if (!check.ok) return { ok: false, message: check.message };
      setAdminKey(key);
      set({ status: "authenticated" });
      return { ok: true };
    },
    logout: (notice) => logout(notice),
    dispose() {
      setUnauthorizedHandler(undefined);
    },
  };
}
