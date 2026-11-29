# T-070 — Add the Next.js build stage to Dockerfile.api and the docker CI job

- **Milestone:** M7 · Docker, compose and deployment
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-053, T-037
- **Branch:** `feat/t-070-dockerfile-admin-stage`
- **Status:** todo

## Scope
Multi-stage: pnpm build then copy out/ into the python image; docker CI job (changes-detection, feeds ci-ok).

## Acceptance
`docker build` succeeds in CI; admin served from the container.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
