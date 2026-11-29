# T-002 — GitHub Actions CI

- **Milestone:** M0 · Bootstrap & tooling
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-001
- **Branch:** `feat/t-002-ci-workflows`
- **Status:** todo

## Scope
Workflows: backend (ruff check+format, pyright, pytest), openapi.json freshness, admin (pnpm lint, typecheck, build, gen:api no-diff), docker build, gitleaks. Concurrency cancel, caching, pinned action versions. Jobs for admin, openapi and docker are added by the tickets that create those artefacts. Skipping is done with job-level `if:` / a changes-detection job (never workflow-level path filters), and a single always-running aggregate job `ci-ok` is the only required check, so skipped jobs never block a PR. Manual step for the user, exactly: enable branch protection on main with: PR required, required approvals = 0, required status check = `ci-ok` only, no force-push, linear history (approvals must be 0: author, reviewers and merger share one GitHub identity).

## Acceptance
CI runs on PR and push to main and is green; required checks listed in docs/contributing.md.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
