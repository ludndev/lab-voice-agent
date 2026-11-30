/**
 * The join state machine, free of React and of the browser (every side effect is injected,
 * so the order of the steps is unit-tested under Node).
 *
 *   idle -> ready -> requesting-mic -> exchanging -> connecting -> connected -> ended | error
 *                \-> error (link incomplete, insecure context, unsupported browser)
 *
 * Order on click (one user gesture, important on iOS Safari):
 *   1. the audio context is created and resumed, synchronously;
 *   2. the microphone permission is asked FIRST: a refusal does not burn the one-shot key;
 *   3. only then is the key exchanged (`POST /v1/calls/{id}/join`);
 *   4. the media connection is opened and the microphone track already obtained is published.
 *
 * The key is kept in memory only, sent once and dropped as soon as the server has answered
 * (a failed exchange never allows another attempt, except when the request itself never got an
 * answer: a network error, where a manual retry is safe because the server answers 410 if the
 * key was in fact consumed). Nothing here retries by itself.
 */

import { classifyConnectError, classifyDisconnect } from "@/lib/join/disconnect";
import type { UnsupportedKind } from "@/lib/join/environment";
import { checkLivekitUrl } from "@/lib/join/environment";
import type { ExchangeResult, JoinCredentials } from "@/lib/join/exchange";
import { applyCaption, type Caption, type CaptionUpdate } from "@/lib/join/captions";
import { classifyMicError } from "@/lib/join/mic";
import {
  endMessage,
  failureMessage,
  isRetryable,
  type EndKind,
  type FailureKind,
} from "@/lib/join/messages";
import type { JoinParams } from "@/lib/join/params";

export type Phase =
  | "idle"
  | "ready"
  | "requesting-mic"
  | "exchanging"
  | "connecting"
  | "connected"
  | "ended"
  | "error";

export interface JoinState {
  phase: Phase;
  /** Set in `error`. */
  failure?: { kind: FailureKind; message: string; retryable: boolean };
  /** Set in `ended`. */
  end?: { kind: EndKind; message: string };
  muted: boolean;
  agentPresent: boolean;
  reconnecting: boolean;
  /** The browser blocks audio playback until the user touches the page. */
  audioBlocked: boolean;
  captions: Caption[];
  /** Call length in seconds, set in `ended` (and in `error` after a connection). */
  durationS?: number;
}

export interface SessionEvents {
  onAgentPresence(present: boolean): void;
  onReconnecting(reconnecting: boolean): void;
  onCaption(update: CaptionUpdate): void;
  onAudioBlocked(blocked: boolean): void;
  /** `reason` is the LiveKit `DisconnectReason` number. */
  onDisconnected(reason: number | undefined): void;
}

export interface SessionHandle {
  disconnect(): Promise<void>;
  setMuted(muted: boolean): Promise<void>;
  startAudio(): Promise<void>;
}

export interface JoinDeps {
  support(): UnsupportedKind | undefined;
  pageProtocol(): string;
  /** Sync, called first in the click handler: creates and resumes the audio context. */
  prepareAudio(): void;
  /** Asks the microphone permission. Rejects with the `getUserMedia` error. */
  requestMic(): Promise<MediaStreamTrack>;
  exchange(params: JoinParams): Promise<ExchangeResult>;
  connect(credentials: JoinCredentials, mic: MediaStreamTrack, events: SessionEvents): Promise<SessionHandle>;
  /** Starts the level meter on the microphone track; returns the stop function. */
  startMeter(track: MediaStreamTrack, onLevel: (level: number) => void): () => void;
  /** Called once the key is spent or refused: drops every in-memory copy. */
  releaseKey(): void;
  now(): number;
}

const INITIAL: JoinState = {
  phase: "idle",
  muted: false,
  agentPresent: false,
  reconnecting: false,
  audioBlocked: false,
  captions: [],
};

/** Margin kept before the token expires when a connection is retried with the same token. */
const TOKEN_MARGIN_S = 15;

export type Listener = () => void;

export class JoinController {
  private state: JoinState = INITIAL;
  private readonly listeners = new Set<Listener>();
  private readonly levelListeners = new Set<(level: number) => void>();
  private params: JoinParams | undefined;
  private credentials: { value: JoinCredentials; at: number } | undefined;
  private mic: MediaStreamTrack | undefined;
  private session: SessionHandle | undefined;
  private stopMeter: (() => void) | undefined;
  private startedAt: number | undefined;
  private busy = false;
  /** Bumped on every attempt and on teardown: late callbacks of an older attempt are ignored. */
  private epoch = 0;

  constructor(private readonly deps: JoinDeps) {}

  // -- store --

  getState = (): JoinState => this.state;

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  subscribeLevel(listener: (level: number) => void): () => void {
    this.levelListeners.add(listener);
    return () => this.levelListeners.delete(listener);
  }

  private set(patch: Partial<JoinState>): void {
    this.state = { ...this.state, ...patch };
    for (const listener of this.listeners) listener();
  }

  // -- steps --

  /** Called once the link has been read. Nothing is consumed here. */
  init(params: JoinParams | undefined): void {
    if (this.state.phase !== "idle") return;
    this.params = params;
    const unsupported = this.deps.support();
    if (unsupported) return this.fail(unsupported);
    if (!params) return this.fail("invalid_link");
    this.set({ phase: "ready" });
  }

  /** The click on « Rejoindre » (or « Réessayer »). The only place where the key is used. */
  async start(): Promise<void> {
    const phase = this.state.phase;
    const retry = phase === "error" && this.state.failure?.retryable === true;
    if (this.busy || (phase !== "ready" && !retry)) return;
    this.busy = true;
    const epoch = ++this.epoch;
    try {
      this.deps.prepareAudio(); // before any await: still inside the user gesture
      this.set({ phase: "requesting-mic", failure: undefined });

      let mic: MediaStreamTrack;
      try {
        mic = await this.deps.requestMic();
      } catch (error) {
        if (epoch !== this.epoch) return;
        return this.fail(classifyMicError(error)); // the key has not been used
      }
      if (epoch !== this.epoch) {
        mic.stop();
        return;
      }
      this.mic = mic;

      let credentials = this.usableCredentials();
      if (!credentials) {
        if (this.credentials) return this.failAfterMic("link_gone"); // token expired, key spent
        const params = this.params;
        if (!params) return this.failAfterMic("link_gone");
        this.set({ phase: "exchanging" });
        const result = await this.deps.exchange(params);
        if (epoch !== this.epoch) return;
        if (!result.ok) {
          if (result.kind !== "network") this.spendKey(); // an answer was received: the key is burned
          return this.failAfterMic(result.kind, result.retryAfterS);
        }
        this.spendKey();
        const urlCheck = checkLivekitUrl(result.credentials.livekitUrl, this.deps.pageProtocol());
        if (!urlCheck.ok) return this.failAfterMic("bad_response");
        this.credentials = { value: result.credentials, at: this.deps.now() };
        credentials = result.credentials;
      }

      this.set({ phase: "connecting" });
      let session: SessionHandle;
      try {
        session = await this.deps.connect(credentials, mic, this.eventsFor(epoch));
      } catch (error) {
        if (epoch !== this.epoch) return;
        const kind = classifyConnectError(error);
        if (!isRetryable(kind)) this.credentials = undefined; // refused for good: do not retry with it
        return this.failAfterMic(kind);
      }
      if (epoch !== this.epoch) {
        void session.disconnect();
        return;
      }
      this.credentials = undefined; // the token is not needed any more
      this.session = session;
      this.startedAt = this.deps.now();
      this.stopMeter = this.deps.startMeter(mic, (level) => {
        for (const listener of this.levelListeners) listener(level);
      });
      this.set({ phase: "connected" });
    } finally {
      if (epoch === this.epoch) this.busy = false;
    }
  }

  async toggleMute(): Promise<void> {
    const session = this.session;
    if (!session || this.state.phase !== "connected") return;
    const next = !this.state.muted;
    try {
      await session.setMuted(next);
      if (session === this.session) this.set({ muted: next });
    } catch {
      // The state is unchanged: the button still shows the real situation.
    }
  }

  async enableAudio(): Promise<void> {
    try {
      await this.session?.startAudio();
    } catch {
      // Still blocked: the button stays.
    }
  }

  /**
   * « Annuler » while the page is still connecting. Before the key is sent (microphone prompt
   * open) the page returns to `ready` with the key intact; later the key may already be spent,
   * so the call is closed. Whatever the attempt still resolves is ignored and released.
   */
  cancel(): void {
    const phase = this.state.phase;
    if (phase !== "requesting-mic" && phase !== "exchanging" && phase !== "connecting") return;
    this.epoch += 1;
    this.busy = false;
    this.teardown();
    if (phase === "requesting-mic") {
      this.set({ phase: "ready" });
      return;
    }
    this.credentials = undefined;
    if (phase === "exchanging") this.spendKey(); // the request is on its way: the key must not be reused
    this.set({ phase: "ended", end: { kind: "hangup", message: endMessage("hangup") }, reconnecting: false });
  }

  async hangUp(): Promise<void> {
    const session = this.session;
    if (!session) return;
    try {
      await session.disconnect();
    } catch {
      // Closing is best effort: the call is over for the user either way.
    }
    if (session === this.session) this.finish({ type: "ended", kind: "hangup" });
  }

  /** The page is being left: close everything without changing the visible state. */
  dispose(): void {
    this.epoch += 1;
    const session = this.session;
    this.session = undefined;
    this.teardown();
    void session?.disconnect().catch(() => undefined);
  }

  // -- internals --

  private eventsFor(epoch: number): SessionEvents {
    const live = (): boolean => epoch === this.epoch;
    return {
      onAgentPresence: (present) => live() && this.set({ agentPresent: present }),
      onReconnecting: (reconnecting) => live() && this.set({ reconnecting }),
      onAudioBlocked: (audioBlocked) => live() && this.set({ audioBlocked }),
      onCaption: (update) => {
        if (live()) this.set({ captions: applyCaption(this.state.captions, update) });
      },
      onDisconnected: (reason) => {
        // While connecting, a failure comes back through the rejected connect(): do not handle it twice.
        if (!live() || this.state.phase !== "connected") return;
        this.finish(classifyDisconnect(reason));
      },
    };
  }

  private usableCredentials(): JoinCredentials | undefined {
    const held = this.credentials;
    if (!held) return undefined;
    const ageS = (this.deps.now() - held.at) / 1000;
    return ageS < held.value.expiresInS - TOKEN_MARGIN_S ? held.value : undefined;
  }

  private spendKey(): void {
    this.params = undefined;
    this.deps.releaseKey();
  }

  private finish(outcome: ReturnType<typeof classifyDisconnect>): void {
    const durationS =
      this.startedAt === undefined ? undefined : Math.max(0, Math.round((this.deps.now() - this.startedAt) / 1000));
    this.session = undefined;
    this.credentials = undefined;
    this.teardown();
    if (outcome.type === "ended") {
      this.set({
        phase: "ended",
        end: { kind: outcome.kind, message: endMessage(outcome.kind) },
        reconnecting: false,
        durationS,
      });
    } else {
      this.set({
        phase: "error",
        failure: { kind: outcome.kind, message: failureMessage(outcome.kind), retryable: false },
        reconnecting: false,
        durationS,
      });
    }
  }

  private teardown(): void {
    this.stopMeter?.();
    this.stopMeter = undefined;
    this.mic?.stop();
    this.mic = undefined;
    for (const listener of this.levelListeners) listener(0);
  }

  private failAfterMic(kind: FailureKind, retryAfterS?: number): void {
    this.mic?.stop(); // nothing is being captured while the page shows an error
    this.mic = undefined;
    this.fail(kind, retryAfterS);
  }

  private fail(kind: FailureKind, retryAfterS?: number): void {
    this.set({
      phase: "error",
      failure: { kind, message: failureMessage(kind, retryAfterS), retryable: isRetryable(kind) },
    });
  }
}
