/**
 * Browser implementation of the join controller's side effects.
 *
 * Imports only public code: the runtime config, the key exchange and the media session.
 * The admin authentication module (`@/lib/api`, `@/lib/auth`) is deliberately not reachable
 * from here, so the join bundle has no admin key code path.
 */

import { loadConfig } from "@/lib/config";
import type { JoinDeps } from "@/lib/join/controller";
import { checkSupport } from "@/lib/join/environment";
import { exchangeJoinKey } from "@/lib/join/exchange";
import { connectSession } from "@/lib/join/livekit-session";
import { levelFromSamples } from "@/lib/join/mic";
import { releaseJoinParams } from "@/lib/join/params";

type AudioContextCtor = typeof AudioContext;

export function createBrowserDeps(): JoinDeps {
  let audio: AudioContext | undefined;

  return {
    support: () => checkSupport(window),
    pageProtocol: () => window.location.protocol,

    prepareAudio() {
      // Created and resumed synchronously in the click handler: iOS Safari only allows it there.
      try {
        const Ctor: AudioContextCtor | undefined =
          window.AudioContext ?? (window as unknown as { webkitAudioContext?: AudioContextCtor }).webkitAudioContext;
        if (!Ctor) return;
        audio ??= new Ctor();
        void audio.resume().catch(() => undefined);
      } catch {
        audio = undefined; // the meter is a convenience: the call works without it
      }
    },

    async requestMic() {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: false,
      });
      const [track] = stream.getAudioTracks();
      if (!track) {
        for (const t of stream.getTracks()) t.stop();
        throw new DOMException("no audio track", "NotFoundError");
      }
      return track;
    },

    async exchange(params) {
      const { apiBaseUrl } = await loadConfig();
      return exchangeJoinKey(apiBaseUrl, params.id, params.key);
    },

    connect: connectSession,

    startMeter(track, onLevel) {
      const ctx = audio;
      if (!ctx) return () => undefined;
      let frame = 0;
      let stopped = false;
      let last = 0;
      const source = ctx.createMediaStreamSource(new MediaStream([track]));
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 512;
      source.connect(analyser); // not connected to the speakers: no echo
      const samples = new Uint8Array(analyser.fftSize);
      const tick = (time: number): void => {
        if (stopped) return;
        if (time - last >= 50) {
          last = time;
          analyser.getByteTimeDomainData(samples);
          onLevel(levelFromSamples(samples));
        }
        frame = requestAnimationFrame(tick);
      };
      frame = requestAnimationFrame(tick);
      return () => {
        stopped = true;
        cancelAnimationFrame(frame);
        source.disconnect();
        analyser.disconnect();
      };
    },

    releaseKey: releaseJoinParams,
    now: () => Date.now(),
  };
}
