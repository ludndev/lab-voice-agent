/** Display helpers (French). Pure functions, no DOM. */

/** Number of characters as the server counts them (code points, not UTF-16 units). */
export function charCount(value: string): number {
  return Array.from(value).length;
}

/** "10 min", "1 min 30 s", "45 s". */
export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  if (minutes === 0) return `${rest} s`;
  if (rest === 0) return `${minutes} min`;
  return `${minutes} min ${rest} s`;
}

export function formatMs(ms: number | null | undefined): string | undefined {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return undefined;
  return `${Math.round(ms)} ms`;
}

/** Local date and time, French. Returns undefined for a missing or invalid date. */
export function formatDateTime(iso: string | null | undefined): string | undefined {
  if (!iso) return undefined;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return undefined;
  return new Intl.DateTimeFormat("fr-FR", { dateStyle: "medium", timeStyle: "medium" }).format(date);
}

export function retentionText(days: number): string {
  if (days <= 0) return "Conservées sans limite (0 jour : aucune suppression automatique)";
  return days === 1 ? "1 jour" : `${days} jours`;
}

/** Strips control characters and caps the length: text coming from the server, shown as plain text. */
export function safeText(value: string | null | undefined, max = 200): string {
  if (!value) return "";
  const clean = value.replace(/[\u0000-\u001f\u007f-\u009f]/g, " ").trim();
  return clean.length > max ? `${clean.slice(0, max - 1)}…` : clean;
}
