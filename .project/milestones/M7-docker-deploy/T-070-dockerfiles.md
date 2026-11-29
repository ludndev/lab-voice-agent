# T-070 — Multi-stage Dockerfiles (api+admin build, agent) with healthchecks

- **Milestone:** M7 · Docker, compose and deployment
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-053, T-033
- **Branch:** `feat/t-070-dockerfiles`
- **Status:** todo

## Scope
Dockerfile.api (pnpm build then python image copying out/), Dockerfile.agent (download-files for silero/turn-detector models), non-root, uv frozen sync, .dockerignore; adds the path-filtered docker CI job.

## Acceptance
`docker build` succeeds in CI.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
