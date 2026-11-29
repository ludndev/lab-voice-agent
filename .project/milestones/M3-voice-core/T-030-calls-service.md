# T-030 — Call state machine, join keys, LiveKit room/token/dispatch

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-023
- **Branch:** `feat/t-030-calls-service`
- **Status:** todo

## Scope
core/services/calls.py: ringing/active/completed/missed/rejected/failed transitions, single-use 5-min join key (hash only), room call-<id>, explicit dispatch of `voice-agent`, 60s missed timer, room deleted and channel call ended on missed/rejected/failed (no orphan room), startup sweep of stale ringing/active rows (timers are in-process). Read current livekit-api docs first.

## Acceptance
Unit tests: state machine, key single-use/expiry (410), missed timeout.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
