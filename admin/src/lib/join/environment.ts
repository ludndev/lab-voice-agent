/**
 * Browser capability checks done before anything is consumed: a join key must never be burned
 * on a browser that cannot place the call.
 */

export interface EnvironmentLike {
  isSecureContext?: boolean;
  navigator?: { mediaDevices?: { getUserMedia?: unknown } };
  RTCPeerConnection?: unknown;
  WebSocket?: unknown;
}

export type UnsupportedKind = "insecure_context" | "unsupported_browser";

export function checkSupport(env: EnvironmentLike): UnsupportedKind | undefined {
  // `getUserMedia` is undefined on an insecure origin (http, except localhost): check the context first.
  if (env.isSecureContext === false) return "insecure_context";
  if (typeof env.navigator?.mediaDevices?.getUserMedia !== "function") return "unsupported_browser";
  if (typeof env.RTCPeerConnection !== "function") return "unsupported_browser";
  if (typeof env.WebSocket !== "function") return "unsupported_browser";
  return undefined;
}

export type LivekitUrlCheck = { ok: true; url: string } | { ok: false };

/**
 * The media server address returned by the API. On an https page only `wss://` is accepted
 * (mixed content would be blocked anyway, and `ws://` would carry the call in clear text); on a
 * plain http page (local development on localhost) `ws://` is allowed too.
 */
export function checkLivekitUrl(raw: unknown, pageProtocol: string): LivekitUrlCheck {
  if (typeof raw !== "string" || raw.length > 2048) return { ok: false };
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    return { ok: false };
  }
  if (parsed.protocol === "wss:") return { ok: true, url: raw };
  if (parsed.protocol === "ws:" && pageProtocol !== "https:") return { ok: true, url: raw };
  return { ok: false };
}
