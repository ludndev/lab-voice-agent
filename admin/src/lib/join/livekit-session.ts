/**
 * The media connection (livekit-client), the only module that imports the SDK. Browser only:
 * it is loaded by a dynamic `import()` so the SDK never runs during the static prerender.
 *
 * A fresh `Room` is created per connection and every handler checks `room === live`: events of
 * a room that was closed or replaced are ignored (lesson of the throwaway spike page).
 * Nothing is logged: the token and the key never reach the console.
 */

import type { JoinCredentials } from "@/lib/join/exchange";
import type { SessionEvents, SessionHandle } from "@/lib/join/controller";
import {
  ATTR_FINAL,
  ATTR_SEGMENT_ID,
  ATTR_TRACK_ID,
  MAX_CAPTION_CHARS,
  TRANSCRIPTION_TOPIC,
} from "@/lib/join/captions";
import { DISCONNECT } from "@/lib/join/disconnect";

type Livekit = typeof import("livekit-client");

let sdk: Promise<Livekit> | undefined;

/** Loads the SDK chunk (same origin, bundled). Safe to call early: it has no side effect. */
export function loadLivekit(): Promise<Livekit> {
  sdk ??= import("livekit-client");
  return sdk;
}

let sdkQuieted = false;

/**
 * Keeps the SDK's own console output at warnings. `setDefaultLevel` only sets the in-memory
 * level; `setLogLevel` would persist the level in `localStorage` (the `loglevel` library), which
 * this page must never write.
 */
function quietSdk(lk: Livekit): void {
  if (sdkQuieted) return;
  sdkQuieted = true;
  for (const name of Object.values(lk.LoggerNames)) lk.getLogger(name).setDefaultLevel("warn");
}

export async function connectSession(
  credentials: JoinCredentials,
  mic: MediaStreamTrack,
  events: SessionEvents,
): Promise<SessionHandle> {
  const lk = await loadLivekit();
  quietSdk(lk);

  // The numbers in disconnect.ts must stay equal to the SDK enum.
  const sameNumbers: boolean =
    lk.DisconnectReason.CLIENT_INITIATED === DISCONNECT.CLIENT_INITIATED &&
    lk.DisconnectReason.DUPLICATE_IDENTITY === DISCONNECT.DUPLICATE_IDENTITY &&
    lk.DisconnectReason.PARTICIPANT_REMOVED === DISCONNECT.PARTICIPANT_REMOVED &&
    lk.DisconnectReason.ROOM_DELETED === DISCONNECT.ROOM_DELETED;
  if (!sameNumbers) throw new Error("disconnect reasons out of sync");

  const room = new lk.Room({ adaptiveStream: false, dynacast: false });
  let live: InstanceType<Livekit["Room"]> | undefined = room;
  const r = room;

  const audioHost = document.createElement("div");
  audioHost.hidden = true;
  audioHost.setAttribute("aria-hidden", "true");
  document.body.appendChild(audioHost);

  const agentPresent = (): boolean => {
    for (const p of r.remoteParticipants.values()) {
      if (p.kind === lk.ParticipantKind.AGENT) return true;
    }
    return false;
  };
  const cleanup = (): void => {
    live = undefined;
    audioHost.remove();
  };

  r.on(lk.RoomEvent.TrackSubscribed, (track) => {
    if (r !== live || track.kind !== lk.Track.Kind.Audio) return;
    audioHost.appendChild(track.attach());
  });
  r.on(lk.RoomEvent.TrackUnsubscribed, (track) => {
    if (r !== live) return;
    for (const element of track.detach()) element.remove();
  });
  r.on(lk.RoomEvent.ParticipantConnected, () => r === live && events.onAgentPresence(agentPresent()));
  r.on(lk.RoomEvent.ParticipantDisconnected, () => r === live && events.onAgentPresence(agentPresent()));
  r.on(lk.RoomEvent.Reconnecting, () => r === live && events.onReconnecting(true));
  r.on(lk.RoomEvent.Reconnected, () => r === live && events.onReconnecting(false));
  r.on(lk.RoomEvent.AudioPlaybackStatusChanged, () => r === live && events.onAudioBlocked(!r.canPlaybackAudio));
  r.on(lk.RoomEvent.Disconnected, (reason) => {
    if (r !== live) return;
    cleanup();
    events.onDisconnected(reason);
  });

  r.registerTextStreamHandler(TRANSCRIPTION_TOPIC, async (reader, sender) => {
    if (r !== live) return;
    const emit = (text: string, attributes: Record<string, string> | undefined): void => {
      if (r !== live) return;
      events.onCaption({
        segmentId: attributes?.[ATTR_SEGMENT_ID],
        senderIdentity: sender.identity,
        localIdentity: r.localParticipant.identity,
        text,
        final: attributes?.[ATTR_FINAL] === "true",
        isTranscription: attributes?.[ATTR_TRACK_ID] !== undefined,
        streamId: reader.info.id,
      });
    };
    let text = "";
    try {
      for await (const chunk of reader) {
        if (r !== live) return;
        text = (text + chunk).slice(0, MAX_CAPTION_CHARS * 2);
        emit(text, reader.info.attributes);
      }
      emit(text, reader.info.attributes); // the trailer carries `lk.transcription_final`
    } catch {
      // A stream cut off by a disconnect: the caption keeps what arrived.
    }
  });

  try {
    await r.connect(credentials.livekitUrl, credentials.token);
    if (r !== live) throw new Error("closed while connecting");
    try {
      await r.startAudio(); // inside the click chain on most browsers; otherwise the button shows
    } catch {
      // Blocked: reported just below.
    }
    events.onAudioBlocked(!r.canPlaybackAudio);
    // The track obtained at the click is handed over (no second permission prompt on iOS).
    const track = new lk.LocalAudioTrack(mic, undefined, true);
    await r.localParticipant.publishTrack(track, {
      source: lk.Track.Source.Microphone,
      name: "microphone",
    });
    events.onAgentPresence(agentPresent());
    return {
      async disconnect() {
        await r.disconnect();
      },
      async setMuted(muted: boolean) {
        if (muted) await track.mute();
        else await track.unmute();
      },
      async startAudio() {
        await r.startAudio();
        events.onAudioBlocked(!r.canPlaybackAudio);
      },
    };
  } catch (error) {
    cleanup();
    await r.disconnect().catch(() => undefined);
    throw error;
  }
}
