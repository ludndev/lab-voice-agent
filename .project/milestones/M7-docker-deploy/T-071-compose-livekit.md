# T-071 — docker-compose.yml, livekit.yaml, traefik.example.yml

- **Milestone:** M7 · Docker, compose and deployment
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-070
- **Branch:** `feat/t-071-compose-livekit`
- **Status:** todo

## Scope
Services api/agent/livekit, healthchecks, volumes, ports/TURN notes, optional Traefik labels.

## Acceptance
`docker compose config` valid; services healthy.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
