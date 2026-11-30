/**
 * The join exchange: `POST /v1/calls/{call_id}/join` with `{ key }`.
 *
 * This route is PUBLIC. The client built here has no middleware: no `Authorization` header is
 * ever added, and nothing from the admin session (`@/lib/api`) is imported. Cookies and the
 * `Referer` are not sent. The key goes in the JSON body only, never in a URL.
 */

import createClient from "openapi-fetch";
import type { paths } from "@/api/schema";
import type { FailureKind } from "@/lib/join/messages";

export interface JoinCredentials {
  livekitUrl: string;
  token: string;
  identity: string;
  room: string;
  expiresInS: number;
}

export type ExchangeResult =
  | { ok: true; credentials: JoinCredentials }
  | { ok: false; kind: FailureKind; retryAfterS?: number };

export type FetchLike = (request: Request) => Promise<Response>;

const TIMEOUT_MS = 15000;

/** `Retry-After` in seconds (the HTTP-date form is not used by the API). */
export function parseRetryAfter(value: string | null | undefined): number | undefined {
  if (value === null || value === undefined || !/^\d{1,6}$/.test(value.trim())) return undefined;
  const seconds = Number(value.trim());
  return seconds >= 1 ? Math.min(seconds, 3600) : undefined;
}

function isString(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

export function parseCredentials(body: unknown): JoinCredentials | undefined {
  if (typeof body !== "object" || body === null) return undefined;
  const raw = body as Record<string, unknown>;
  if (!isString(raw.livekit_url) || !isString(raw.token) || !isString(raw.identity) || !isString(raw.room)) {
    return undefined;
  }
  const expires = typeof raw.expires_in === "number" && raw.expires_in > 0 ? raw.expires_in : 300;
  return {
    livekitUrl: raw.livekit_url,
    token: raw.token,
    identity: raw.identity,
    room: raw.room,
    expiresInS: expires,
  };
}

/** Maps a non-200 status to a failure kind. All of them burn the key. */
export function failureForStatus(status: number): FailureKind {
  if (status === 410) return "link_gone";
  if (status === 429) return "rate_limited";
  if (status === 404 || status === 400 || status === 422) return "rejected_request";
  if (status >= 500) return "server_error";
  return "rejected_request";
}

export async function exchangeJoinKey(
  baseUrl: string,
  callId: string,
  key: string,
  fetchImpl?: FetchLike,
): Promise<ExchangeResult> {
  const client = createClient<paths>({
    baseUrl,
    credentials: "omit",
    referrerPolicy: "no-referrer",
    cache: "no-store",
  });
  try {
    const { data, response } = await client.POST("/v1/calls/{call_id}/join", {
      params: { path: { call_id: callId } },
      body: { key },
      signal: AbortSignal.timeout(TIMEOUT_MS),
      ...(fetchImpl ? { fetch: fetchImpl } : {}),
    });
    if (response.ok) {
      const credentials = parseCredentials(data);
      return credentials ? { ok: true, credentials } : { ok: false, kind: "bad_response" };
    }
    const kind = failureForStatus(response.status);
    if (kind === "rate_limited") {
      return { ok: false, kind, retryAfterS: parseRetryAfter(response.headers.get("retry-after")) };
    }
    return { ok: false, kind };
  } catch {
    return { ok: false, kind: "network" };
  }
}
