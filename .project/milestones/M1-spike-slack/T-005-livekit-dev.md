# T-005 — Dev LiveKit server, make livekit-dev, tunnel/HTTPS how-to

- **Milestone:** M1 · Phase 0 — Slack Calls API spike (go/no-go)
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-002
- **Branch:** `feat/t-005-livekit-dev`
- **Status:** todo

## Scope
deploy/livekit.yaml, minimal deploy/docker-compose.yml with the livekit service only, `make livekit-dev`, docs/runbook.md section on HTTPS (tunnel or Traefik) and wss://, ports, TURN over TLS 443 for mobile networks. Needed by the spike and by the M3 gate.

## Acceptance
livekit service starts under docker compose (verified in CI or by the user); `docker compose config` valid.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
