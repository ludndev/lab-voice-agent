# T-080 — Scenario G automated: 401/410, no secrets in logs or bundle

- **Milestone:** M8 · Acceptance, security and hardening
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-031, T-053
- **Branch:** `feat/t-080-security-tests`
- **Status:** todo

## Scope
pytest checks + grep job over logs and out/ bundle.

## Acceptance
CI green.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
