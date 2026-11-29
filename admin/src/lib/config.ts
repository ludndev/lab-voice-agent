/**
 * Runtime configuration, loaded once from `/config.json` (served next to the pages).
 *
 * It is a public file edited on the server without rebuilding the export: it must never
 * contain a secret. `apiBaseUrl: ""` means "same origin" (the API serves the pages).
 */

export interface RuntimeConfig {
  /** Base URL of the API, without trailing slash. Empty string: same origin. */
  apiBaseUrl: string;
}

export const CONFIG_URL = "/config.json";
export const DEFAULT_CONFIG: RuntimeConfig = { apiBaseUrl: "" };

export function parseConfig(raw: unknown): RuntimeConfig {
  if (typeof raw !== "object" || raw === null) return DEFAULT_CONFIG;
  const value = (raw as Record<string, unknown>).apiBaseUrl;
  if (typeof value !== "string") return DEFAULT_CONFIG;
  return { apiBaseUrl: value.trim().replace(/\/+$/, "") };
}

let pending: Promise<RuntimeConfig> | undefined;

/** Loads `/config.json` once per page load. A missing or invalid file means same origin. */
export function loadConfig(): Promise<RuntimeConfig> {
  pending ??= fetch(CONFIG_URL, { cache: "no-store" })
    .then((response) => (response.ok ? response.json() : null))
    .then(parseConfig)
    .catch(() => DEFAULT_CONFIG);
  return pending;
}

/** Test helper: forget the cached config. */
export function resetConfigForTests(): void {
  pending = undefined;
}
