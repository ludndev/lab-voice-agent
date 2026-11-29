# T-037 — Dockerfile.api (no admin stage yet), Dockerfile.agent, compose api+agent+livekit

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-005, T-033, T-035
- **Branch:** `feat/t-037-dockerfiles-compose-core`
- **Status:** todo

## Scope
Multi-stage uv images, non-root, healthchecks, download-files for agent models, compose adds api and agent to the T-005 livekit service. Admin build stage is added later by T-070.

## Acceptance
`docker compose config` valid in CI; images build; healthy verified in CI or by the user.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
