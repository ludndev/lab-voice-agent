/**
 * Live captions from the agent's `lk.transcription` text streams.
 *
 * Each stream carries the text of one speech segment (`lk.segment_id`). The agent opens one
 * stream per segment and appends to it while it speaks; the user's transcript arrives as
 * complete replacements. In both cases the text accumulated by one stream replaces the text
 * of its segment. `lk.transcription_final` ("true") marks the segment as complete; its value
 * can be set by the stream header or by the closing trailer.
 *
 * Captions are plain strings rendered as React text: never HTML.
 */

export const TRANSCRIPTION_TOPIC = "lk.transcription";
export const ATTR_SEGMENT_ID = "lk.segment_id";
export const ATTR_FINAL = "lk.transcription_final";
export const ATTR_TRACK_ID = "lk.transcribed_track_id";

export const MAX_CAPTIONS = 40;
export const MAX_CAPTION_CHARS = 1500;
const MAX_SEGMENT_ID_CHARS = 128;

export type CaptionRole = "agent" | "user";

export interface Caption {
  /** Segment id (or a generated id when the stream has none). */
  id: string;
  role: CaptionRole;
  text: string;
  final: boolean;
}

export interface CaptionUpdate {
  segmentId: string | undefined;
  /** Sender of the stream (the transcribed participant). */
  senderIdentity: string;
  localIdentity: string;
  /** Text accumulated by the stream so far. */
  text: string;
  /** Value of `lk.transcription_final`, when present. */
  final: boolean;
  /** Present on transcriptions of audio (`lk.transcribed_track_id`). */
  isTranscription: boolean;
  /** Used only to build an id when the segment id is missing. */
  streamId: string;
}

export function roleOf(senderIdentity: string, localIdentity: string): CaptionRole {
  return senderIdentity === localIdentity ? "user" : "agent";
}

function clip(text: string): string {
  return text.length > MAX_CAPTION_CHARS ? `${text.slice(0, MAX_CAPTION_CHARS)}…` : text;
}

/** Strips control characters (except the line break) that have no place in a caption. */
export function sanitizeCaption(text: string): string {
  return text.replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, "").trim();
}

/** Applies one update and returns a new list (the input is not mutated). */
export function applyCaption(list: readonly Caption[], update: CaptionUpdate): Caption[] {
  const text = clip(sanitizeCaption(update.text));
  const rawId = update.segmentId ?? `stream-${update.streamId}`;
  const id = rawId.slice(0, MAX_SEGMENT_ID_CHARS);
  const role = roleOf(update.senderIdentity, update.localIdentity);
  const index = list.findIndex((c) => c.id === id && c.role === role);
  const next = list.slice();
  if (index >= 0) {
    const current = next[index];
    if (current === undefined) return next;
    // A late interim must not reopen or shorten a segment that is already final.
    if (current.final && !update.final) return next;
    if (text === "" && !update.final) return next;
    next[index] = { ...current, text: text === "" ? current.text : text, final: current.final || update.final };
  } else {
    if (text === "") return next;
    next.push({ id, role, text, final: update.final });
  }
  return next.length > MAX_CAPTIONS ? next.slice(next.length - MAX_CAPTIONS) : next;
}
