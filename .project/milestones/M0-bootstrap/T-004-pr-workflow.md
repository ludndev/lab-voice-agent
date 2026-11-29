# T-004 — PR template, contributing guide, adversarial review procedure

- **Milestone:** M0 · Bootstrap & tooling
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-001, T-002
- **Branch:** `feat/t-004-pr-workflow`
- **Status:** todo

## Scope
.github/pull_request_template.md, docs/contributing.md (branching, conventional commits, review loop, merge rules), docs/review-checklist.md (what the adversarial reviewer must attack). User-facing docs are in French, code and commits in English.

## Notes
T-002 left the CI description in `docs/ci.md`; `docs/contributing.md` must link it and list the required check `ci-ok`.

## Acceptance
Template renders; procedure matches .project/README.md.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
