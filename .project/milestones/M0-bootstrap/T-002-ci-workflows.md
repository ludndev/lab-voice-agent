# T-002 — GitHub Actions CI

- **Milestone:** M0 · Bootstrap & tooling
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-001
- **Branch:** `feat/t-002-ci-workflows`
- **Status:** todo

## Scope
Workflows: backend (ruff check+format, pyright, pytest), openapi.json freshness, admin (pnpm lint, typecheck, build, gen:api no-diff), docker build, gitleaks. Concurrency cancel, caching, pinned action versions. Jobs for admin, openapi and docker are added by the tickets that create those artefacts (T-023, T-035, T-070); jobs run only when their paths exist. Docker build is path-filtered (agent image is heavy). Manual step for the user: enable branch protection on main (PR required, required checks, no force-push, linear history).

## Acceptance
CI runs on PR and push to main and is green; required checks listed in docs/contributing.md.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
