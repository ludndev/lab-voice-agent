# T-031 — POST/GET /v1/calls, hangup, join, transcript delete, LiveKit webhook

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-030, T-039
- **Branch:** `feat/t-031-calls-routes-webhooks`
- **Status:** todo

## Scope
Routes + signature-verified /webhooks/livekit (participant_joined/left, room_finished), channel-sync hooks via Channel interface.

## Acceptance
API tests incl. 410 on reused/expired key, 401 on bad admin key, webhook signature rejection.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
