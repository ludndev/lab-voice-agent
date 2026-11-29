# T-003 — Shared contracts: ORM models, Channel interface, architecture doc

- **Milestone:** M0 · Bootstrap & tooling
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-001, T-002
- **Branch:** `feat/t-003-shared-contracts`
- **Status:** done

## Scope
`core/models.py`, `channels/base.py` (Channel, CallsPort, StartedCall), docs/architecture.md in French (call lifecycle, state machine, module ownership, router registry file so parallel tickets do not collide on api/main.py), copy of the build prompt under docs/spec/ (without personal data). DECISION to record here: how the agent process gets config and writes transcripts. Default (a): API puts resolved config (no keys) in dispatch metadata; agent writes transcript_turn/call_event straight to the shared DB (SQLite WAL on a shared volume, or Postgres). Option (b), an internal authenticated API endpoint, changes scope and needs the user's agreement.

## Notes
The agent-to-database decision is recorded in `docs/architecture.md` (section "Décision").

## Acceptance
Models import cleanly; pyright passes; architecture doc matches the models.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
