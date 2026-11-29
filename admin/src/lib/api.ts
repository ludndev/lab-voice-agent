/**
 * Typed API client (openapi-fetch) with a Bearer middleware.
 *
 * The admin key lives in memory and is mirrored in `sessionStorage` (cleared when the tab
 * closes) so that a page reload keeps the session. It is never written to `localStorage`
 * and never part of the bundle. The key is only attached to requests aimed at the configured
 * API origin, and a 401 on an authenticated request notifies the auth controller.
 */

import createClient, { type Client, type Middleware } from "openapi-fetch";
import type { paths } from "@/api/schema";
import { loadConfig } from "@/lib/config";
import { INVALID_KEY_FORMAT_MESSAGE, problemMessage, thrownMessage } from "@/lib/problem";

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

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | undefined;

/** Registers the callback run when the API answers 401 to a request that carried the key. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | undefined): void {
  unauthorizedHandler = handler;
}

function originOf(url: string): string | undefined {
  try {
    return new URL(url, globalThis.location?.href).origin;
  } catch {
    return undefined;
  }
}

/**
 * Bearer middleware. `baseUrl` is the configured `apiBaseUrl` ("" = same origin): the key is
 * never attached to a request whose origin differs from it.
 */
export function createAuthMiddleware(baseUrl: string): Middleware {
  const allowedOrigin = originOf(baseUrl || "/");
  const sendsKey = (request: Request): boolean =>
    allowedOrigin !== undefined && originOf(request.url) === allowedOrigin;
  return {
    onRequest({ request }) {
      const key = getAdminKey();
      if (key && sendsKey(request)) request.headers.set("Authorization", `Bearer ${key}`);
      return request;
    },
    onResponse({ request, response }) {
      if (response.status === 401 && request.headers.has("Authorization")) {
        unauthorizedHandler?.();
      }
      return response;
    },
  };
}

export function createApiClient(baseUrl: string): ApiClient {
  const client = createClient<paths>({ baseUrl });
  client.use(createAuthMiddleware(baseUrl));
  return client;
}

/** HTTP header values are ISO-8859-1: keep to printable ASCII so `Headers` never throws. */
export function isValidKeyFormat(key: string): boolean {
  return /^[\x20-\x7e]+$/.test(key);
}

const CHECK_TIMEOUT_MS = 8000;

export type KeyCheck =
  | { ok: true }
  | { ok: false; reason: "unauthorized" | "server" | "network" | "invalid_format"; message: string };

/**
 * Validates an admin key with `GET /v1/status` (typed client, Bearer). The key is passed to
 * this one call only: nothing is stored here and the 401 handler is not triggered.
 */
export async function checkAdminKey(
  baseUrl: string,
  key: string,
  fetchImpl?: (request: Request) => Promise<Response>,
): Promise<KeyCheck> {
  if (!isValidKeyFormat(key)) {
    return { ok: false, reason: "invalid_format", message: INVALID_KEY_FORMAT_MESSAGE };
  }
  const client = createClient<paths>({ baseUrl, headers: { Authorization: `Bearer ${key}` } });
  try {
    const { response, error } = await client.GET("/v1/status", {
      signal: AbortSignal.timeout(CHECK_TIMEOUT_MS),
      ...(fetchImpl ? { fetch: fetchImpl } : {}),
    });
    if (response.ok) return { ok: true };
    if (response.status === 401) {
      return { ok: false, reason: "unauthorized", message: problemMessage(401, error) };
    }
    return { ok: false, reason: "server", message: problemMessage(response.status, error) };
  } catch {
    return { ok: false, reason: "network", message: thrownMessage() };
  }
}

let clientPromise: Promise<ApiClient> | undefined;

/** The shared client, created once the runtime config (`/config.json`) is loaded. */
export function getApiClient(): Promise<ApiClient> {
  clientPromise ??= loadConfig().then((config) => createApiClient(config.apiBaseUrl));
  return clientPromise;
}
