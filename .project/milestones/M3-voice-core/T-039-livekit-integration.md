# T-039 — LiveKit room/token/dispatch, 60s missed timer, room cleanup, startup sweep

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-030, T-032
- **Branch:** `feat/t-039-livekit-integration`
- **Status:** done

## Scope
Create room call-<id>, explicit dispatch of `voice-agent` with metadata (resolved config, no keys), short-lived tokens, 60s missed timer, room deleted and channel call ended on missed/rejected/failed (no orphan), startup sweep of stale ringing/active rows. Read current livekit-api docs first.

## Notes
When `Call.channel_call_id` is None (fallback button mode), skip every channel call that needs it (`add_participant`, `remove_participant`, `end_call`).

## Acceptance
Tests with a fake LiveKit API client; scenario C logic covered.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
