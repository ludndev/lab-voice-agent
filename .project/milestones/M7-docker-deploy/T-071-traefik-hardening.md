# T-071 — traefik.example.yml, volumes/backups notes, TURN/443 guidance

- **Milestone:** M7 · Docker, compose and deployment
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-070
- **Branch:** `feat/t-071-traefik-hardening`
- **Status:** todo

## Scope
Optional Traefik labels, persistence volumes, ports and TURN over TLS guidance.

## Acceptance
`docker compose config` valid in CI.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
