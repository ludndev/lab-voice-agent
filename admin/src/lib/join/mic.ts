/** Microphone helpers: `getUserMedia` errors mapped to a stable kind, and the level computation. */

export type MicErrorKind = "mic_denied" | "mic_not_found" | "mic_in_use" | "mic_error";

export function classifyMicError(error: unknown): MicErrorKind {
  const name =
    typeof error === "object" && error !== null && "name" in error
      ? String((error as { name: unknown }).name)
      : "";
  switch (name) {
    case "NotAllowedError":
    case "PermissionDeniedError":
    case "SecurityError":
      return "mic_denied";
    case "NotFoundError":
    case "DevicesNotFoundError":
    case "OverconstrainedError":
      return "mic_not_found";
    case "NotReadableError":
    case "TrackStartError":
    case "AbortError":
      return "mic_in_use";
    default:
      return "mic_error";
  }
}

/** Root-mean-square level of 8-bit time-domain samples (128 = silence), scaled so speech fills the bar. */
export function levelFromSamples(samples: ArrayLike<number>): number {
  const n = samples.length;
  if (n === 0) return 0;
  let sum = 0;
  for (let i = 0; i < n; i += 1) {
    const v = ((samples[i] ?? 128) - 128) / 128;
    sum += v * v;
  }
  return Math.min(1, Math.sqrt(sum / n) * 3);
}
