# T-071 — Full docker-compose.yml (api, agent, livekit), traefik.example.yml

- **Milestone:** M7 · Docker, compose and deployment
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-070, T-005
- **Branch:** `feat/t-071-compose-full`
- **Status:** todo

## Scope
Adds api and agent to the T-005 compose, healthchecks, volumes, optional Traefik labels.

## Acceptance
`docker compose config` valid in CI; services healthy verified by the user or CI.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
