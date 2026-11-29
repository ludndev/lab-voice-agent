# T-042 — Outbound POST /v1/calls to DM + participant/end synchronisation

- **Milestone:** M4 · Phase 3 — Slack complete
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-041
- **Branch:** `feat/t-042-outbound-sync`
- **Status:** todo

## Scope
Adds GET /v1/channels/{channel}/users route. Phase-0 Q4 fallback implemented (Block Kit button to /join) when app cannot create call alone.

## Acceptance
Integration test with fake Channel.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
