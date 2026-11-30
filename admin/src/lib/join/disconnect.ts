/**
 * What a LiveKit disconnect or connect failure means for the user.
 *
 * `DisconnectReason` values come from the LiveKit protocol (livekit-client re-exports them);
 * the numbers are kept here so this module has no dependency on the SDK and can be tested
 * under Node. `livekit-session.ts` asserts at compile time that they match the SDK enum.
 */

import type { EndKind, FailureKind } from "@/lib/join/messages";

export const DISCONNECT = {
  UNKNOWN_REASON: 0,
  CLIENT_INITIATED: 1,
  DUPLICATE_IDENTITY: 2,
  SERVER_SHUTDOWN: 3,
  PARTICIPANT_REMOVED: 4,
  ROOM_DELETED: 5,
  STATE_MISMATCH: 6,
  JOIN_FAILURE: 7,
  MIGRATION: 8,
  SIGNAL_CLOSE: 9,
} as const;

export type DisconnectOutcome =
  | { type: "ended"; kind: EndKind }
  | { type: "failure"; kind: FailureKind };

/**
 * The agent ends a call by deleting the room (`ROOM_DELETED`); a hangup from the API or the
 * channel removes the participant: both are normal ends, not errors. A second tab taking the
 * same identity is reported as such. Anything else (server stop, lost signal) is a lost call.
 */
export function classifyDisconnect(reason: number | undefined): DisconnectOutcome {
  switch (reason) {
    case DISCONNECT.CLIENT_INITIATED:
      return { type: "ended", kind: "hangup" };
    case DISCONNECT.ROOM_DELETED:
      return { type: "ended", kind: "agent_ended" };
    case DISCONNECT.PARTICIPANT_REMOVED:
      return { type: "ended", kind: "removed" };
    case DISCONNECT.DUPLICATE_IDENTITY:
      return { type: "failure", kind: "duplicate_identity" };
    default:
      return { type: "failure", kind: "connection_lost" };
  }
}

/** `ConnectionErrorReason` values of livekit-client (`NotAllowed` and `LeaveRequest`). */
const NOT_ALLOWED = 0;
const LEAVE_REQUEST = 4;
const WEBSOCKET = 6;

/**
 * Why `room.connect()` failed.
 *
 * A full room is not refused at the WebSocket upgrade: LiveKit accepts the socket, then sends a
 * leave request whose reason is `JOIN_FAILURE` ("room has exceeded its max participants",
 * observed on the real server v1.13.11). With `max_participants=1` that is a second human
 * identity in the call. The SDK reports it as `ConnectionError` with `reason: LeaveRequest` and
 * the disconnect reason in `context`.
 *
 * In practice (real server, SDK 2.24.1) the socket is more often closed before that first message
 * is read, and the SDK reports `reason: WebSocket` after its own `/rtc/v1/validate` check passed
 * (token valid, room exists). That cannot be told from a proxy that breaks WebSocket upgrades, so
 * it gets a hedged, retryable message that names the likely cause (`connect_refused`).
 * Server text is never displayed.
 */
export function classifyConnectError(error: unknown): FailureKind {
  if (typeof error !== "object" || error === null) return "connect_failed";
  const e = error as { reason?: unknown; status?: unknown; message?: unknown; context?: unknown };
  if (e.reason === LEAVE_REQUEST) {
    if (e.context === DISCONNECT.JOIN_FAILURE) return "room_full";
    if (e.context === DISCONNECT.DUPLICATE_IDENTITY) return "duplicate_identity";
    return "connection_lost";
  }
  if (e.reason === WEBSOCKET) return "connect_refused";
  if (e.reason === NOT_ALLOWED) {
    const message = typeof e.message === "string" ? e.message.toLowerCase() : "";
    if (/(max|limit|full)/.test(message) && /(participant|room)/.test(message)) return "room_full";
    // Any other refusal (expired token, wrong room): the credentials cannot be used again.
    return "connection_lost";
  }
  return "connect_failed";
}
