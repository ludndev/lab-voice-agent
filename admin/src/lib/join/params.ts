/**
 * Reading the join link (`/join/?id=<call id>&k=<join key>`).
 *
 * The key is a one-shot secret: it is read once, kept in memory only, and removed from the
 * address bar at once so it does not stay in the history, screenshots or `Referer` headers.
 * The fragment form (`/join/#id=...&k=...`) is accepted too: a fragment is never sent to a server.
 */

export interface JoinParams {
  id: string;
  key: string;
}

export interface LocationLike {
  pathname: string;
  search: string;
  hash: string;
}

/** Call ids are ULIDs; the pattern is generous but rejects anything that could change a URL path. */
const ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;
/** Join keys are url-safe tokens; the API refuses more than 2048 characters. */
const KEY_PATTERN = /^[A-Za-z0-9_\-.~]{1,512}$/;

function pick(source: string): { id?: string; k?: string } {
  const params = new URLSearchParams(source.replace(/^[?#]/, ""));
  return { id: params.get("id") ?? undefined, k: params.get("k") ?? undefined };
}

/** Parses the query string, then the fragment (a fragment fills what the query did not give). */
export function parseJoinParams(search: string, hash: string): JoinParams | undefined {
  const fromSearch = pick(search);
  const fromHash = pick(hash);
  const id = (fromSearch.id ?? fromHash.id ?? "").trim();
  const key = (fromSearch.k ?? fromHash.k ?? "").trim();
  if (!ID_PATTERN.test(id) || !KEY_PATTERN.test(key)) return undefined;
  return { id, key };
}

/** True when the address carries anything that must not stay visible. */
export function hasLinkMaterial(location: LocationLike): boolean {
  return location.search !== "" || location.hash !== "";
}

let captured: { value: JoinParams | undefined } | undefined;

/**
 * Reads the link once per page load and returns the same answer afterwards (React strict mode
 * runs effects twice, and the address bar is cleaned after the first read).
 */
export function captureJoinParams(location: LocationLike): JoinParams | undefined {
  captured ??= { value: parseJoinParams(location.search, location.hash) };
  return captured.value;
}

/** Drops the in-memory copy once the key has been sent (or refused): it cannot be reused. */
export function releaseJoinParams(): void {
  captured = { value: undefined };
}

/** Test helper. */
export function resetJoinParamsForTests(): void {
  captured = undefined;
}

/** Replaces the current history entry with the bare path (no query, no fragment). */
export function cleanAddressBar(
  location: LocationLike,
  history: { replaceState(data: unknown, unused: string, url?: string | URL | null): void; state: unknown },
): void {
  if (!hasLinkMaterial(location)) return;
  try {
    history.replaceState(history.state, "", location.pathname);
  } catch {
    // Some embedded browsers forbid it: the key is still only kept in memory.
  }
}
