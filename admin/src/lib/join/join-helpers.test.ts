import { beforeEach, describe, expect, it, vi } from "vitest";
import { applyCaption, MAX_CAPTIONS, MAX_CAPTION_CHARS, roleOf, type Caption, type CaptionUpdate } from "@/lib/join/captions";
import { classifyConnectError, classifyDisconnect, DISCONNECT } from "@/lib/join/disconnect";
import { checkLivekitUrl, checkSupport } from "@/lib/join/environment";
import { formatDuration, statusLine } from "@/lib/join/format";
import { classifyMicError, levelFromSamples } from "@/lib/join/mic";
import { failureMessage, GONE_MESSAGE, isRetryable } from "@/lib/join/messages";
import {
  captureJoinParams,
  cleanAddressBar,
  parseJoinParams,
  releaseJoinParams,
  resetJoinParamsForTests,
} from "@/lib/join/params";

describe("parseJoinParams", () => {
  it("reads the query form built by the API", () => {
    expect(parseJoinParams("?id=01HZX&k=abc_DEF-123", "")).toEqual({ id: "01HZX", key: "abc_DEF-123" });
  });
  it("accepts the fragment form", () => {
    expect(parseJoinParams("", "#id=01HZX&k=abc")).toEqual({ id: "01HZX", key: "abc" });
  });
  it("rejects missing, empty or unsafe values", () => {
    expect(parseJoinParams("", "")).toBeUndefined();
    expect(parseJoinParams("?id=01HZX", "")).toBeUndefined();
    expect(parseJoinParams("?id=&k=abc", "")).toBeUndefined();
    expect(parseJoinParams("?id=../admin&k=abc", "")).toBeUndefined();
    expect(parseJoinParams("?id=a&k=" + "x".repeat(600), "")).toBeUndefined();
    expect(parseJoinParams("?id=a&k=a b", "")).toBeUndefined();
  });
});

describe("captureJoinParams / cleanAddressBar", () => {
  beforeEach(() => resetJoinParamsForTests());

  it("returns the same answer after the address bar was cleaned (strict mode runs effects twice)", () => {
    const first = captureJoinParams({ pathname: "/join/", search: "?id=a1&k=k1", hash: "" });
    const second = captureJoinParams({ pathname: "/join/", search: "", hash: "" });
    expect(first).toEqual({ id: "a1", key: "k1" });
    expect(second).toEqual(first);
  });

  it("forgets the key once released", () => {
    captureJoinParams({ pathname: "/join/", search: "?id=a1&k=k1", hash: "" });
    releaseJoinParams();
    expect(captureJoinParams({ pathname: "/join/", search: "?id=a1&k=k1", hash: "" })).toBeUndefined();
  });

  it("replaces the history entry with the bare path", () => {
    const replaceState = vi.fn();
    cleanAddressBar({ pathname: "/join/", search: "?id=a&k=b", hash: "#x" }, { replaceState, state: { s: 1 } });
    expect(replaceState).toHaveBeenCalledWith({ s: 1 }, "", "/join/");
  });

  it("does nothing on a clean address and survives a forbidden replaceState", () => {
    const replaceState = vi.fn();
    cleanAddressBar({ pathname: "/join/", search: "", hash: "" }, { replaceState, state: null });
    expect(replaceState).not.toHaveBeenCalled();
    expect(() =>
      cleanAddressBar(
        { pathname: "/join/", search: "?k=1", hash: "" },
        {
          replaceState: () => {
            throw new Error("denied");
          },
          state: null,
        },
      ),
    ).not.toThrow();
  });
});

describe("checkSupport", () => {
  const ok = {
    isSecureContext: true,
    navigator: { mediaDevices: { getUserMedia: () => undefined } },
    RTCPeerConnection: function () {},
    WebSocket: function () {},
  };
  it("accepts a capable browser", () => expect(checkSupport(ok)).toBeUndefined());
  it("reports an insecure context before anything else", () => {
    expect(checkSupport({ ...ok, isSecureContext: false, navigator: {} })).toBe("insecure_context");
  });
  it("reports a browser without getUserMedia or WebRTC", () => {
    expect(checkSupport({ ...ok, navigator: { mediaDevices: {} } })).toBe("unsupported_browser");
    expect(checkSupport({ ...ok, RTCPeerConnection: undefined })).toBe("unsupported_browser");
  });
});

describe("checkLivekitUrl", () => {
  it("accepts wss everywhere", () => {
    expect(checkLivekitUrl("wss://lk.example.org", "https:").ok).toBe(true);
  });
  it("refuses ws on an https page, allows it on http (localhost development)", () => {
    expect(checkLivekitUrl("ws://lk.example.org", "https:").ok).toBe(false);
    expect(checkLivekitUrl("ws://localhost:7880", "http:").ok).toBe(true);
  });
  it("refuses other schemes and garbage", () => {
    expect(checkLivekitUrl("https://lk.example.org", "https:").ok).toBe(false);
    expect(checkLivekitUrl("javascript:alert(1)", "http:").ok).toBe(false);
    expect(checkLivekitUrl("nope", "http:").ok).toBe(false);
    expect(checkLivekitUrl(42, "http:").ok).toBe(false);
  });
});

describe("microphone helpers", () => {
  it("classifies getUserMedia errors", () => {
    expect(classifyMicError({ name: "NotAllowedError" })).toBe("mic_denied");
    expect(classifyMicError({ name: "NotFoundError" })).toBe("mic_not_found");
    expect(classifyMicError({ name: "NotReadableError" })).toBe("mic_in_use");
    expect(classifyMicError(new Error("x"))).toBe("mic_error");
    expect(classifyMicError(null)).toBe("mic_error");
  });
  it("computes a level between 0 and 1", () => {
    expect(levelFromSamples(new Uint8Array(256).fill(128))).toBe(0);
    expect(levelFromSamples([])).toBe(0);
    const loud = new Uint8Array(256).map((_, i) => (i % 2 ? 255 : 0));
    expect(levelFromSamples(loud)).toBe(1);
  });
});

describe("disconnect classification", () => {
  it("treats a deleted room, a removal and a hangup as normal ends", () => {
    expect(classifyDisconnect(DISCONNECT.ROOM_DELETED)).toEqual({ type: "ended", kind: "agent_ended" });
    expect(classifyDisconnect(DISCONNECT.PARTICIPANT_REMOVED)).toEqual({ type: "ended", kind: "removed" });
    expect(classifyDisconnect(DISCONNECT.CLIENT_INITIATED)).toEqual({ type: "ended", kind: "hangup" });
  });
  it("treats a duplicate identity and an unknown reason as failures", () => {
    expect(classifyDisconnect(DISCONNECT.DUPLICATE_IDENTITY)).toEqual({ type: "failure", kind: "duplicate_identity" });
    expect(classifyDisconnect(DISCONNECT.SERVER_SHUTDOWN)).toEqual({ type: "failure", kind: "connection_lost" });
    expect(classifyDisconnect(undefined)).toEqual({ type: "failure", kind: "connection_lost" });
  });
  it("recognises a full room and retryable connection errors", () => {
    expect(classifyConnectError({ reason: 0, status: 403, message: "room participant limit reached" })).toBe("room_full");
    expect(classifyConnectError({ reason: 0, status: 401, message: "invalid token" })).toBe("connection_lost");
    expect(classifyConnectError({ reason: 4, context: DISCONNECT.JOIN_FAILURE })).toBe("room_full");
    expect(classifyConnectError({ reason: 4, context: DISCONNECT.DUPLICATE_IDENTITY })).toBe("duplicate_identity");
    expect(classifyConnectError({ reason: 4, context: DISCONNECT.ROOM_DELETED })).toBe("connection_lost");
    expect(classifyConnectError({ reason: 6, message: "websocket error" })).toBe("connect_refused");
    expect(classifyConnectError({ reason: 1, message: "unreachable" })).toBe("connect_failed");
    expect(classifyConnectError(new Error("boom"))).toBe("connect_failed");
  });
});

describe("messages", () => {
  it("uses the specified wording for a gone link", () => {
    expect(failureMessage("link_gone")).toBe(
      "Ce lien d'appel a expiré ou a déjà été utilisé. Demandez un nouvel appel.",
    );
    expect(GONE_MESSAGE).toBe(failureMessage("link_gone"));
  });
  it("shows Retry-After when known", () => {
    expect(failureMessage("rate_limited", 12)).toContain("12 s");
    expect(failureMessage("rate_limited")).toContain("Patientez");
  });
  it("only allows a retry where the key is still usable", () => {
    expect(isRetryable("mic_denied")).toBe(true);
    expect(isRetryable("network")).toBe(true);
    expect(isRetryable("connect_refused")).toBe(true);
    expect(isRetryable("link_gone")).toBe(false);
    expect(isRetryable("rate_limited")).toBe(false);
    expect(isRetryable("room_full")).toBe(false);
  });
  it("formats durations and status lines", () => {
    expect(formatDuration(45)).toBe("45 s");
    expect(formatDuration(125)).toBe("2 min 05 s");
    expect(statusLine("connected", true, false)).toContain("en ligne");
    expect(statusLine("connected", false, false)).toContain("En attente");
    expect(statusLine("connected", true, true)).toContain("reconnexion");
    expect(statusLine("ready", false, false)).toBeNull();
  });
});

describe("captions", () => {
  const base: CaptionUpdate = {
    segmentId: "SG_1",
    senderIdentity: "agent-1",
    localIdentity: "user-X",
    text: "Bonjour",
    final: false,
    isTranscription: true,
    streamId: "st1",
  };

  it("tells the user from the agent by the sender identity", () => {
    expect(roleOf("user-X", "user-X")).toBe("user");
    expect(roleOf("agent-1", "user-X")).toBe("agent");
  });

  it("replaces a segment's text as the stream grows and marks it final", () => {
    let list: Caption[] = applyCaption([], base);
    list = applyCaption(list, { ...base, text: "Bonjour, comment" });
    list = applyCaption(list, { ...base, text: "Bonjour, comment allez-vous ?", final: true });
    expect(list).toEqual([{ id: "SG_1", role: "agent", text: "Bonjour, comment allez-vous ?", final: true }]);
  });

  it("does not reopen a final segment with a late interim update", () => {
    let list = applyCaption([], { ...base, final: true });
    list = applyCaption(list, { ...base, text: "autre", final: false });
    expect(list[0]?.text).toBe("Bonjour");
  });

  it("keeps one entry per role and segment", () => {
    let list = applyCaption([], base);
    list = applyCaption(list, { ...base, senderIdentity: "user-X", text: "Salut" });
    expect(list.map((c) => c.role)).toEqual(["agent", "user"]);
  });

  it("ignores empty text and strips control characters", () => {
    expect(applyCaption([], { ...base, text: "   " })).toEqual([]);
    expect(applyCaption([], { ...base, text: "a\u0000b\u001bc" })[0]?.text).toBe("abc");
  });

  it("keeps markup as text (it is rendered by React as a string)", () => {
    expect(applyCaption([], { ...base, text: "<img src=x onerror=alert(1)>" })[0]?.text).toBe(
      "<img src=x onerror=alert(1)>",
    );
  });

  it("caps the history and the length of a caption", () => {
    let list: Caption[] = [];
    for (let i = 0; i < MAX_CAPTIONS + 10; i += 1) list = applyCaption(list, { ...base, segmentId: `S${i}` });
    expect(list).toHaveLength(MAX_CAPTIONS);
    expect(list[0]?.id).toBe("S10");
    const long = applyCaption([], { ...base, text: "x".repeat(MAX_CAPTION_CHARS * 3) });
    expect(long[0]?.text.length).toBeLessThanOrEqual(MAX_CAPTION_CHARS + 1);
  });

  it("builds an id from the stream when the segment id is missing", () => {
    expect(applyCaption([], { ...base, segmentId: undefined })[0]?.id).toBe("stream-st1");
  });
});
