/**
 * Maps API errors (`application/problem+json`: `title`, `detail`, `code`) to French messages.
 *
 * The server text (`title`, `detail`) is never displayed: messages come from a fixed table
 * keyed by the stable `code` (then by HTTP status). Only a `code` that looks like an
 * identifier is echoed, as plain text. Components render the result as a React text node,
 * never as HTML.
 */

export interface Problem {
  code?: string;
  title?: string;
  detail?: string;
}

const CODE_PATTERN = /^[a-z][a-z0-9_]{0,39}$/;

/** Extracts the known string members of a problem+json body; anything else is ignored. */
export function parseProblem(body: unknown): Problem {
  if (typeof body !== "object" || body === null) return {};
  const raw = body as Record<string, unknown>;
  const problem: Problem = {};
  if (typeof raw.code === "string") problem.code = raw.code;
  if (typeof raw.title === "string") problem.title = raw.title;
  if (typeof raw.detail === "string") problem.detail = raw.detail;
  return problem;
}

const BY_CODE = new Map<string, string>(Object.entries({
  unauthorized: "Clé d'administration refusée.",
  validation_error: "Les données envoyées ne sont pas valides.",
  not_found: "Élément introuvable.",
  conflict: "Cette action entre en conflit avec l'état actuel.",
  rate_limited: "Trop de requêtes : réessayez dans un instant.",
}));

const BY_STATUS = new Map<number, string>(Object.entries({
  400: "Requête invalide.",
  401: "Clé d'administration refusée.",
  403: "Accès refusé.",
  404: "Élément introuvable.",
  409: "Cette action entre en conflit avec l'état actuel.",
  422: "Les données envoyées ne sont pas valides.",
  429: "Trop de requêtes : réessayez dans un instant.",
}).map(([status, text]) => [Number(status), text] as [number, string]));

export const NETWORK_ERROR_MESSAGE =
  "Impossible de joindre l'API. Vérifiez la connexion et l'adresse configurée.";
export const SERVER_ERROR_MESSAGE = "Le serveur a rencontré une erreur. Réessayez plus tard.";
export const GENERIC_ERROR_MESSAGE = "Une erreur est survenue.";

/** French message for an HTTP error response (`status` and the parsed JSON body, if any). */
export function problemMessage(status: number | undefined, body?: unknown): string {
  const { code } = parseProblem(body);
  const known = code !== undefined ? BY_CODE.get(code) : undefined;
  let message: string;
  if (known) message = known;
  else if (status !== undefined && status >= 500) message = SERVER_ERROR_MESSAGE;
  else if (status !== undefined && BY_STATUS.has(status)) message = BY_STATUS.get(status) ?? GENERIC_ERROR_MESSAGE;
  else message = GENERIC_ERROR_MESSAGE;
  if (!known && code !== undefined && CODE_PATTERN.test(code)) {
    message += ` (code : ${code})`;
  }
  return message;
}

/** French message for something thrown by `fetch` (offline, DNS, CORS, aborted). */
export function thrownMessage(): string {
  return NETWORK_ERROR_MESSAGE;
}

export const INVALID_KEY_FORMAT_MESSAGE = "La clé contient des caractères non pris en charge.";
