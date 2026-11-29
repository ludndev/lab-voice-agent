# T-081 — Whole-repo adversarial audit and fix pass

- **Milestone:** M8 · Acceptance, security and hardening
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-080, T-072
- **Branch:** `feat/t-081-final-audit`
- **Status:** todo

## Scope
Independent Opus reviewers on security, correctness, docs vs reality.

## Acceptance
No open high-severity finding.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
