/**
 * Turns the typed client's `{ data, error, response }` into one result type the pages use.
 *
 * Nothing the server writes is displayed: `message` comes from the fixed French table of
 * `problem.ts`, and a 422 body is reduced to `issues` (a field name and a validation `type`).
 * Field names are only ever used through an allowlist (`fields.ts`).
 */

import { type ApiClient, getApiClient } from "@/lib/api";
import { NETWORK_ERROR_MESSAGE, problemMessage } from "@/lib/problem";

export interface FieldIssue {
  /** Second element of a `["body", field, ...]` location, or undefined for any other shape. */
  field: string | undefined;
  /** Pydantic validation type (`string_too_short`, `value_error`...), or "" when absent. */
  type: string;
}

export interface ApiFailure {
  ok: false;
  /** HTTP status; 0 when no response was received (network error, abort). */
  status: number;
  message: string;
  issues: readonly FieldIssue[];
  aborted: boolean;
}

export type ApiResult<T> = { ok: true; data: T } | ApiFailure;

const MAX_ISSUES = 50;

/** Reads the `errors` list of a problem+json body defensively (no assumption on its shape). */
export function parseIssues(body: unknown): FieldIssue[] {
  if (typeof body !== "object" || body === null) return [];
  const errors = (body as Record<string, unknown>).errors;
  if (!Array.isArray(errors)) return [];
  const issues: FieldIssue[] = [];
  for (const entry of errors.slice(0, MAX_ISSUES)) {
    if (typeof entry !== "object" || entry === null) continue;
    const raw = entry as Record<string, unknown>;
    const loc: unknown = raw.loc;
    const field =
      Array.isArray(loc) && loc[0] === "body" && typeof loc[1] === "string" ? loc[1] : undefined;
    issues.push({ field, type: typeof raw.type === "string" ? raw.type : "" });
  }
  return issues;
}

export function failure(status: number, body?: unknown): ApiFailure {
  return {
    ok: false,
    status,
    message: problemMessage(status, body),
    issues: status === 422 ? parseIssues(body) : [],
    aborted: false,
  };
}

interface Settled<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

/** Runs one typed call. A thrown error is a network failure (or an abort). */
export async function callApi<T>(
  run: (client: ApiClient) => Promise<Settled<T>>,
): Promise<ApiResult<T>> {
  try {
    const client = await getApiClient();
    const { data, error, response } = await run(client);
    if (response.ok && data !== undefined) return { ok: true, data };
    return failure(response.status, error);
  } catch (caught) {
    const aborted = caught instanceof DOMException && caught.name === "AbortError";
    return { ok: false, status: 0, message: NETWORK_ERROR_MESSAGE, issues: [], aborted };
  }
}
