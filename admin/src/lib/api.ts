/**
 * Typed API client (openapi-fetch) with a Bearer middleware.
 *
 * The admin key lives in memory and is mirrored in `sessionStorage` (cleared when the tab
 * closes) so that a page reload keeps the session. It is never written to `localStorage`
 * and never part of the bundle. The login screen arrives with T-050.
 */

import createClient, { type Client, type Middleware } from "openapi-fetch";
import type { paths } from "@/api/schema";
import { loadConfig } from "@/lib/config";

export type ApiClient = Client<paths>;

export const ADMIN_KEY_STORAGE_KEY = "voicelab.adminKey";

let memoryKey: string | undefined;
let storageRead = false;

function storage(): Storage | undefined {
  try {
    return typeof sessionStorage === "undefined" ? undefined : sessionStorage;
  } catch {
    return undefined; // blocked storage (privacy mode, sandboxed iframe)
  }
}

/** Returns the admin key, or undefined when the user has not signed in. */
export function getAdminKey(): string | undefined {
  if (memoryKey === undefined && !storageRead) {
    storageRead = true;
    try {
      memoryKey = storage()?.getItem(ADMIN_KEY_STORAGE_KEY) ?? undefined;
    } catch {
      memoryKey = undefined;
    }
  }
  return memoryKey;
}

export function setAdminKey(key: string): void {
  memoryKey = key;
  storageRead = true;
  try {
    storage()?.setItem(ADMIN_KEY_STORAGE_KEY, key);
  } catch {
    // The key stays in memory only: the session ends with the page.
  }
}

export function clearAdminKey(): void {
  memoryKey = undefined;
  storageRead = true;
  try {
    storage()?.removeItem(ADMIN_KEY_STORAGE_KEY);
  } catch {
    // Nothing to clear.
  }
}

/** Test helper: forget the in-memory state (the storage is left to the test). */
export function resetAdminKeyForTests(): void {
  memoryKey = undefined;
  storageRead = false;
}

export const authMiddleware: Middleware = {
  onRequest({ request }) {
    const key = getAdminKey();
    if (key) request.headers.set("Authorization", `Bearer ${key}`);
    return request;
  },
};

export function createApiClient(baseUrl: string): ApiClient {
  const client = createClient<paths>({ baseUrl });
  client.use(authMiddleware);
  return client;
}

let clientPromise: Promise<ApiClient> | undefined;

/** The shared client, created once the runtime config (`/config.json`) is loaded. */
export function getApiClient(): Promise<ApiClient> {
  clientPromise ??= loadConfig().then((config) => createApiClient(config.apiBaseUrl));
  return clientPromise;
}
