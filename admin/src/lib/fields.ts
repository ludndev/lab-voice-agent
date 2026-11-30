/**
 * Field errors shared by the forms: the French wording of server validation types and the
 * mapping of a 422 body to input messages.
 *
 * The server's `msg` is never shown. A field name coming from `loc` is only used when it is in
 * the form's allowlist (a `Set`), and every table is a `Map`, so a hostile `loc` or `type` such
 * as `__proto__` or `constructor` can never reach an inherited property.
 */

import type { FieldIssue } from "@/lib/request";

/** Field name to message. Insertion order is not significant. */
export type FieldErrors = ReadonlyMap<string, string>;

export const NO_ERRORS: FieldErrors = new Map();

/** Generic wording by validation type (Pydantic). Anything else falls back to the field's own message. */
const TYPE_MESSAGES = new Map<string, string>([
  ["missing", "Ce champ est obligatoire."],
  ["string_too_short", "Valeur trop courte."],
  ["string_too_long", "Valeur trop longue."],
  ["greater_than_equal", "Valeur trop petite."],
  ["less_than_equal", "Valeur trop grande."],
  ["int_parsing", "Nombre entier attendu."],
  ["int_type", "Nombre entier attendu."],
  ["literal_error", "Valeur non reconnue."],
  ["enum", "Valeur non reconnue."],
  ["extra_forbidden", "Champ non accepté."],
]);

export interface FieldSpec {
  /** Fields the form accepts from a server error (anything else is a form-level error). */
  allowed: ReadonlySet<string>;
  /** Message when the server type has no generic wording, by field. */
  fallback: ReadonlyMap<string, string>;
  /** Message used for `value_error` per field (rules the client cannot fully repeat). */
  valueError?: ReadonlyMap<string, string>;
}

export interface MappedIssues {
  errors: FieldErrors;
  /** True when at least one issue could not be attached to a known field. */
  unmapped: boolean;
}

/** Attaches server issues to inputs. The first issue of a field wins. */
export function mapIssues(issues: readonly FieldIssue[], spec: FieldSpec): MappedIssues {
  const errors = new Map<string, string>();
  let unmapped = false;
  for (const issue of issues) {
    const { field } = issue;
    if (field === undefined || !spec.allowed.has(field)) {
      unmapped = true;
      continue;
    }
    if (errors.has(field)) continue;
    const specific = issue.type === "value_error" ? spec.valueError?.get(field) : undefined;
    const message = specific ?? TYPE_MESSAGES.get(issue.type) ?? spec.fallback.get(field);
    errors.set(field, message ?? "Valeur non valide.");
  }
  return { errors, unmapped };
}

/** First field of `order` that has an error: the one that receives focus. */
export function firstInvalid(order: readonly string[], errors: FieldErrors): string | undefined {
  return order.find((field) => errors.has(field));
}

/** A copy of `errors` without `field` (typing in a field clears its message). */
export function withoutError(errors: FieldErrors, field: string): FieldErrors {
  if (!errors.has(field)) return errors;
  const next = new Map(errors);
  next.delete(field);
  return next;
}

/** Characters the server refuses in `model` and `voice` (control, invisible, line separators). */
const FORBIDDEN_CHARS = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;

export function hasForbiddenChars(value: string): boolean {
  return FORBIDDEN_CHARS.test(value);
}

/**
 * Values to show after a successful save: the server's answer when the user has not typed since
 * the submit (`current` still equals `snapshot`), otherwise what the user typed meanwhile, so an
 * edit made while the request was in flight is never discarded.
 */
export function valuesAfterSave<T extends object>(snapshot: T, current: T, next: T): T {
  const keys = Object.keys(snapshot) as (keyof T)[];
  const unchanged = keys.every((key) => {
    const a = snapshot[key];
    const b = current[key];
    if (Array.isArray(a) && Array.isArray(b)) {
      return a.length === b.length && a.every((value, index) => value === b[index]);
    }
    return a === b;
  });
  return unchanged ? next : current;
}
