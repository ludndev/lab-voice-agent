import { describe, expect, it, vi } from "vitest";
import { JoinController, type JoinDeps, type SessionEvents, type SessionHandle } from "@/lib/join/controller";
import { DISCONNECT } from "@/lib/join/disconnect";
import type { ExchangeResult } from "@/lib/join/exchange";

const CREDS = { livekitUrl: "wss://lk.example.org", token: "T", identity: "user-1", room: "call-1", expiresInS: 300 };
const PARAMS = { id: "01HZX", key: "the-key" };

interface Harness {
  deps: JoinDeps;
  calls: string[];
  clock: { t: number };
  events: () => SessionEvents;
  session: SessionHandle & { disconnect: ReturnType<typeof vi.fn>; setMuted: ReturnType<typeof vi.fn> };
  mic: { stop: ReturnType<typeof vi.fn> };
  stopMeter: ReturnType<typeof vi.fn>;
}

function harness(opts: {
  exchange?: () => Promise<ExchangeResult>;
  requestMic?: () => Promise<MediaStreamTrack>;
  connect?: () => Promise<void>;
  support?: () => "insecure_context" | "unsupported_browser" | undefined;
  pageProtocol?: string;
} = {}): Harness {
  const calls: string[] = [];
  const clock = { t: 1000 };
  let events: SessionEvents | undefined;
  const mic = { stop: vi.fn() };
  const stopMeter = vi.fn();
  const session = {
    disconnect: vi.fn(async () => undefined),
    setMuted: vi.fn(async () => undefined),
    startAudio: vi.fn(async () => undefined),
  };
  const deps: JoinDeps = {
    support: opts.support ?? (() => undefined),
    pageProtocol: () => opts.pageProtocol ?? "https:",
    prepareAudio: () => void calls.push("audio"),
    requestMic: async () => {
      calls.push("mic");
      return opts.requestMic ? opts.requestMic() : (mic as unknown as MediaStreamTrack);
    },
    exchange: async () => {
      calls.push("exchange");
      return opts.exchange ? opts.exchange() : { ok: true, credentials: CREDS };
    },
    connect: async (_creds, _mic, ev) => {
      calls.push("connect");
      events = ev;
      if (opts.connect) await opts.connect();
      return session;
    },
    startMeter: () => {
      calls.push("meter");
      return stopMeter;
    },
    releaseKey: () => void calls.push("release"),
    now: () => clock.t,
  };
  return { deps, calls, clock, events: () => events as SessionEvents, session, mic, stopMeter };
}

describe("JoinController", () => {
  it("goes idle -> ready without touching the network, mic or key", () => {
    const h = harness();
    const c = new JoinController(h.deps);
    expect(c.getState().phase).toBe("idle");
    c.init(PARAMS);
    expect(c.getState().phase).toBe("ready");
    expect(h.calls).toEqual([]); // nothing consumed on load
  });

  it("fails at load for an incomplete link, an insecure context or an unsupported browser (nothing consumed)", () => {
    const a = new JoinController(harness().deps);
    a.init(undefined);
    expect(a.getState().failure?.kind).toBe("invalid_link");
    const b = new JoinController(harness({ support: () => "insecure_context" }).deps);
    b.init(PARAMS);
    expect(b.getState().failure).toMatchObject({ kind: "insecure_context", retryable: false });
    expect(b.getState().failure?.message).toContain("HTTPS");
    const c = new JoinController(harness({ support: () => "unsupported_browser" }).deps);
    c.init(PARAMS);
    expect(c.getState().failure?.kind).toBe("unsupported_browser");
  });

  it("on click: audio first, then mic, then exchange, then connect, then meter", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(h.calls).toEqual(["audio", "mic", "exchange", "release", "connect", "meter"]);
    expect(c.getState().phase).toBe("connected");
  });

  it("ignores a second click while busy and a click after connection", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await Promise.all([c.start(), c.start()]);
    await c.start();
    expect(h.calls.filter((x) => x === "exchange")).toHaveLength(1);
  });

  it("a refused microphone does not burn the key, and retry uses the same key", async () => {
    let denied = true;
    const h = harness({
      requestMic: async () => {
        if (denied) throw Object.assign(new Error("x"), { name: "NotAllowedError" });
        return h.mic as unknown as MediaStreamTrack;
      },
    });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(c.getState().failure).toMatchObject({ kind: "mic_denied", retryable: true });
    expect(h.calls).not.toContain("exchange");
    expect(h.calls).not.toContain("release");
    denied = false;
    await c.start(); // « Réessayer »
    expect(c.getState().phase).toBe("connected");
    expect(h.calls.filter((x) => x === "exchange")).toHaveLength(1);
  });

  it("a gone key (410) burns the key: message shown, no retry, microphone released", async () => {
    const h = harness({ exchange: async () => ({ ok: false, kind: "link_gone" }) });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    const s = c.getState();
    expect(s.phase).toBe("error");
    expect(s.failure).toMatchObject({ kind: "link_gone", retryable: false });
    expect(s.failure?.message).toBe("Ce lien d'appel a expiré ou a déjà été utilisé. Demandez un nouvel appel.");
    expect(h.calls).toContain("release");
    expect(h.mic.stop).toHaveBeenCalled();
    await c.start(); // no automatic or manual second exchange
    expect(h.calls.filter((x) => x === "exchange")).toHaveLength(1);
  });

  it("429 carries Retry-After and is final", async () => {
    const h = harness({ exchange: async () => ({ ok: false, kind: "rate_limited", retryAfterS: 9 }) });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(c.getState().failure?.message).toContain("9 s");
    expect(c.getState().failure?.retryable).toBe(false);
  });

  it("a network error on the exchange keeps the key and allows one manual retry", async () => {
    let first = true;
    const h = harness({
      exchange: async () => {
        if (first) {
          first = false;
          return { ok: false, kind: "network" };
        }
        return { ok: true, credentials: CREDS };
      },
    });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(c.getState().failure).toMatchObject({ kind: "network", retryable: true });
    expect(h.calls).not.toContain("release");
    await c.start();
    expect(c.getState().phase).toBe("connected");
  });

  it("refuses a non-wss media url on an https page after the exchange", async () => {
    const h = harness({
      exchange: async () => ({ ok: true, credentials: { ...CREDS, livekitUrl: "ws://lk.example.org" } }),
    });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(c.getState().failure?.kind).toBe("bad_response");
    expect(h.calls).not.toContain("connect");
  });

  it("a full room is a final, specific message", async () => {
    const h = harness({
      connect: async () => {
        throw Object.assign(new Error("leave"), { reason: 4, context: DISCONNECT.JOIN_FAILURE });
      },
    });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(c.getState().failure).toMatchObject({ kind: "room_full", retryable: false });
    expect(c.getState().failure?.message).toContain("déjà en cours");
  });

  it("a transient connection failure can be retried with the same token (no second exchange)", async () => {
    let fail = true;
    const h = harness({
      connect: async () => {
        if (fail) throw Object.assign(new Error("timeout"), { reason: 5 });
      },
    });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(c.getState().failure).toMatchObject({ kind: "connect_failed", retryable: true });
    fail = false;
    h.clock.t += 60_000;
    await c.start();
    expect(c.getState().phase).toBe("connected");
    expect(h.calls.filter((x) => x === "exchange")).toHaveLength(1);
  });

  it("a refused WebSocket (a full room as the SDK reports it) can be retried with the same token", async () => {
    let fail = true;
    const h = harness({
      connect: async () => {
        if (fail) {
          // The SDK also emits Disconnected while connect() rejects: it must not end the attempt twice.
          h.events().onDisconnected(DISCONNECT.JOIN_FAILURE);
          throw Object.assign(new Error("ws"), { reason: 6 });
        }
      },
    });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    expect(c.getState().failure).toMatchObject({ kind: "connect_refused", retryable: true });
    await c.start();
    expect(c.getState().failure?.kind).toBe("connect_refused");
    expect(h.calls.filter((x) => x === "exchange")).toHaveLength(1);
    fail = false;
    await c.start();
    expect(c.getState().phase).toBe("connected");
  });

  it("an expired token is not reused: the link is reported as spent", async () => {
    let fail = true;
    const h = harness({
      connect: async () => {
        if (fail) throw Object.assign(new Error("timeout"), { reason: 5 });
      },
    });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    fail = false;
    h.clock.t += 400_000;
    await c.start();
    expect(c.getState().failure?.kind).toBe("link_gone");
    expect(h.calls.filter((x) => x === "exchange")).toHaveLength(1);
  });

  it("ROOM_DELETED ends the call normally (not an error) with a duration", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    h.clock.t += 75_000;
    h.events().onDisconnected(DISCONNECT.ROOM_DELETED);
    const s = c.getState();
    expect(s.phase).toBe("ended");
    expect(s.end?.kind).toBe("agent_ended");
    expect(s.durationS).toBe(75);
    expect(h.stopMeter).toHaveBeenCalled();
    expect(h.mic.stop).toHaveBeenCalled();
  });

  it("DUPLICATE_IDENTITY is reported as an error and keeps the captions visible", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    h.events().onCaption({
      segmentId: "s1",
      senderIdentity: "agent",
      localIdentity: "user-1",
      text: "Bonjour",
      final: true,
      isTranscription: true,
      streamId: "x",
    });
    h.events().onDisconnected(DISCONNECT.DUPLICATE_IDENTITY);
    expect(c.getState().phase).toBe("error");
    expect(c.getState().failure?.kind).toBe("duplicate_identity");
    expect(c.getState().captions).toHaveLength(1);
  });

  it("hang up disconnects, stops the meter and shows the end screen", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    await c.hangUp();
    expect(h.session.disconnect).toHaveBeenCalled();
    expect(c.getState().phase).toBe("ended");
    expect(c.getState().end?.kind).toBe("hangup");
    expect(h.stopMeter).toHaveBeenCalled();
    h.events().onDisconnected(DISCONNECT.CLIENT_INITIATED); // the SDK event after the hangup: no change
    expect(c.getState().phase).toBe("ended");
  });

  it("mute toggles through the session and tracks presence, reconnection and audio lock", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    await c.toggleMute();
    expect(h.session.setMuted).toHaveBeenLastCalledWith(true);
    expect(c.getState().muted).toBe(true);
    await c.toggleMute();
    expect(c.getState().muted).toBe(false);
    h.events().onAgentPresence(true);
    h.events().onReconnecting(true);
    h.events().onAudioBlocked(true);
    expect(c.getState()).toMatchObject({ agentPresent: true, reconnecting: true, audioBlocked: true });
  });

  it("ignores events of a replaced attempt (stale room guard)", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    await c.start();
    const stale = h.events();
    c.dispose();
    stale.onAgentPresence(true);
    stale.onDisconnected(DISCONNECT.ROOM_DELETED);
    expect(c.getState().agentPresent).toBe(false);
    expect(c.getState().phase).toBe("connected");
  });

  it("dispose while the microphone prompt is open: the key is never sent and the microphone is released", async () => {
    let allow: (track: MediaStreamTrack) => void = () => undefined;
    const h = harness({ requestMic: () => new Promise<MediaStreamTrack>((resolve) => (allow = resolve)) });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    const started = c.start();
    await Promise.resolve();
    c.dispose();
    allow(h.mic as unknown as MediaStreamTrack); // the user answers the prompt after the page was left
    await started;
    expect(h.calls).not.toContain("exchange");
    expect(h.calls).not.toContain("connect");
    expect(h.mic.stop).toHaveBeenCalled();
  });

  it("cancel during the microphone prompt returns to ready with the key intact", async () => {
    let allow: (track: MediaStreamTrack) => void = () => undefined;
    const h = harness({ requestMic: () => new Promise<MediaStreamTrack>((resolve) => (allow = resolve)) });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    const started = c.start();
    await Promise.resolve();
    c.cancel();
    expect(c.getState().phase).toBe("ready");
    allow(h.mic as unknown as MediaStreamTrack);
    await started;
    expect(h.mic.stop).toHaveBeenCalled();
    expect(h.calls).not.toContain("exchange");
    expect(h.calls).not.toContain("release");
    const second = c.start(); // a new click still works with the same key
    await Promise.resolve();
    allow(h.mic as unknown as MediaStreamTrack);
    await second;
    expect(h.calls).toContain("exchange");
    expect(c.getState().phase).toBe("connected");
  });

  it("cancel while the key is being exchanged drops the key and ignores the late answer", async () => {
    let answer: (r: ExchangeResult) => void = () => undefined;
    const h = harness({ exchange: () => new Promise<ExchangeResult>((resolve) => (answer = resolve)) });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    const started = c.start();
    await vi.waitFor(() => expect(c.getState().phase).toBe("exchanging"));
    c.cancel();
    expect(h.calls).toContain("release"); // no in-memory copy of the key is left
    expect(c.getState().phase).toBe("ended");
    answer({ ok: true, credentials: CREDS });
    await started;
    expect(h.calls).not.toContain("connect");
    expect(c.getState().phase).toBe("ended");
    await c.start(); // nothing to retry with
    expect(h.calls.filter((x) => x === "exchange")).toHaveLength(1);
  });

  it("cancel while connecting closes the late session and ends the call", async () => {
    let finish: () => void = () => undefined;
    const h = harness({ connect: () => new Promise<void>((resolve) => (finish = resolve)) });
    const c = new JoinController(h.deps);
    c.init(PARAMS);
    const started = c.start();
    await vi.waitFor(() => expect(c.getState().phase).toBe("connecting"));
    c.cancel();
    expect(c.getState().phase).toBe("ended");
    finish();
    await started;
    expect(h.session.disconnect).toHaveBeenCalled();
    expect(c.getState().phase).toBe("ended");
    expect(h.calls).not.toContain("meter");
  });

  it("sends nothing to the level listeners after teardown except a zero", async () => {
    const h = harness();
    const c = new JoinController(h.deps);
    const levels: number[] = [];
    c.subscribeLevel((l) => levels.push(l));
    c.init(PARAMS);
    await c.start();
    await c.hangUp();
    expect(levels.at(-1)).toBe(0);
  });
});
