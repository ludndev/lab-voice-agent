# T-003 — Shared contracts: ORM models, Channel interface, architecture doc

- **Milestone:** M0 · Bootstrap & tooling
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-001
- **Branch:** `feat/t-003-shared-contracts`
- **Status:** todo

## Scope
`core/models.py`, `channels/base.py` (Channel, CallsPort, StartedCall), docs/architecture.md (call lifecycle, state machine, module ownership), copy of the build prompt under docs/spec/.

## Acceptance
Models import cleanly; pyright passes; architecture doc matches the models.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
