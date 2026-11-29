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
  isValidKeyFormat,
  getAdminKey,
  setAdminKey,
  setUnauthorizedHandler,
} from "@/lib/api";
import { loadConfig } from "@/lib/config";
import { INVALID_KEY_FORMAT_MESSAGE } from "@/lib/problem";

export type AuthStatus = "loading" | "anonymous" | "authenticated";

export interface AuthState {
  status: AuthStatus;
  /** Message shown on the login screen (session ended, key refused by the API). */
  notice?: string;
  /** Non-blocking warning shown in the shell (the stored key could not be re-checked). */
  warning?: string;
  /** Where to move focus after a transition: the content after a login, the key field after a logout. */
  focus?: "main" | "key";
}

export type LoginResult = { ok: true } | { ok: false; message: string };

export const EMPTY_KEY_MESSAGE = "Saisissez la clé d'administration.";
export const OFFLINE_WARNING =
  "Impossible de vérifier la clé enregistrée : l'API est injoignable. La session est conservée.";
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
  let generation = 0; // bumped by logout/init/login: a stale background check is ignored
  let inflight: Promise<LoginResult> | undefined;

  const set = (next: AuthState) => {
    state = next;
    for (const listener of listeners) listener();
  };

  const logout = (notice?: string) => {
    clearAdminKey();
    generation += 1;
    set(notice ? { status: "anonymous", notice, focus: "key" } : { status: "anonymous", focus: "key" });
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
      const stored = getAdminKey();
      if (!stored) {
        set({ status: "anonymous" });
        return;
      }
      // A stored key is re-checked in the background: loading stays neutral until the answer.
      generation += 1;
      const mine = generation;
      set({ status: "loading" });
      void deps.validate(stored).then((check) => {
        if (mine !== generation) return;
        if (check.ok) set({ status: "authenticated" });
        else if (check.reason === "unauthorized" || check.reason === "invalid_format") {
          logout(SESSION_ENDED_MESSAGE);
        }
        else set({ status: "authenticated", warning: OFFLINE_WARNING });
      });
    },
    login(rawKey) {
      // One request at a time: a double submit shares the pending check.
      if (inflight) return inflight;
      const run = (async (): Promise<LoginResult> => {
        const key = rawKey.trim();
        if (!key) return { ok: false, message: EMPTY_KEY_MESSAGE };
        if (!isValidKeyFormat(key)) return { ok: false, message: INVALID_KEY_FORMAT_MESSAGE };
        const check = await deps.validate(key);
        if (!check.ok) return { ok: false, message: check.message };
        setAdminKey(key);
        generation += 1;
        set({ status: "authenticated", focus: "main" });
        return { ok: true };
      })();
      // Cleared after the assignment, even when the async body finished synchronously.
      const tracked = run.finally(() => {
        if (inflight === tracked) inflight = undefined;
      });
      inflight = tracked;
      return tracked;
    },
    logout: (notice) => logout(notice),
    dispose() {
      setUnauthorizedHandler(undefined);
    },
  };
}
