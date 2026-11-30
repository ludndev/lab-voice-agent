# T-031 — POST/GET /v1/calls, hangup, join, transcript delete, LiveKit webhook

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-030, T-039
- **Branch:** `feat/t-031-calls-routes-webhooks`
- **Status:** done

## Scope
Routes + signature-verified /webhooks/livekit (participant_joined/left, room_finished), channel-sync hooks via Channel interface.

## Acceptance
API tests incl. 410 on reused/expired key, 401 on bad admin key, webhook signature rejection.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.

## Notes (hand-off from T-039, see `docs/livekit-integration.md`, section "Câblage restant")
- Call `lifecycle.schedule_missed_timer(call_id)` after `CallService.start_call`; on join / `participant_joined` call `lifecycle.cancel_timer(call_id)` then do the `ringing -> active` transition.
- Route reject, hangup and failures through `CallLifecycle.finish_call(..., background=True)`: request paths must not await slow room/channel side effects inline. `CallService` takes an optional `lifecycle` (pass `app.state.lifecycle` and `rooms=app.state.rooms`); `mark_rejected` and `_fail` delegate to it when set so there is a single path (room delete and `Channel.end_call`).
- Expose ONE 410 problem code for every join-key failure; keep `join_key_invalid/expired/used` in logs only (no oracle).
- mrkdwn escaping and the installer-default allowlist remain T-041.
- The explicit dispatch is refused for a call that is no longer live; `maximum participants` is 1 human identity (agent-kind participants are not counted).
- Hand-off from T-033 (`docs/agent-worker.md`): the API does not retry a dispatch that LiveKit answered with "no servers available" right after a worker registers (seen in a real test; the job never started). Track a bounded dispatch retry (a few attempts, a few seconds apart, inside the 60 s missed window).
- Hand-off from T-033: the agent deletes the room when it ends a call (any reason), so `participant_left` and `room_finished` (reason ROOM_DELETED included) must finalise the call.
- V1 has no rejoin: the join key is single-use and the API completes the call at the first `participant_left`; the agent's 10 s rejoin grace is only a backstop.
- Status of the hand-offs above: the ROOM_DELETED / room_finished finalisation and the no-rejoin rule are implemented in `backend/src/voicelab/api/webhooks.py` (tests in `test_webhooks_api.py`); the bounded dispatch retry is NOT implemented here and stays a follow-up (a dispatch refused with "no servers available" fails the call at creation).
