# Milestones and tickets

| Milestone | Goal | Tickets |
| --- | --- | --- |
| [M0 · Bootstrap & tooling](M0-bootstrap/README.md) | Repo skeleton, quality tooling and the PR workflow so every later change is gated. | 5 |
| [M1 · Phase 0 — Slack Calls API spike (go/no-go)](M1-spike-slack/README.md) | Prove against the real Slack workspace that a call card appears and its join_url opens in the browser. | 4 |
| [M2 · Phase 1 — Foundation](M2-foundation/README.md) | FastAPI backbone: config, DB, auth, errors, status, agent/provider config, OpenAPI + Scalar. M2 and M3 are offline work: they start only if the user allows it in T-000 while the M1 go/no-go is open. A failed Q1/Q2 halts everything. | 5 |
| [M3 · Phase 2 — Voice without Slack](M3-voice-core/README.md) | End-to-end voice: calls service, LiveKit, agent worker, provider factory, join flow, transcripts, metrics. | 10 |
| [M4 · Phase 3 — Slack complete](M4-slack-full/README.md) | /callme, outbound calls, events, participant sync, allowlist. | 4 |
| [M5 · Phase 4 — Admin UI](M5-admin/README.md) | Static Next.js admin: dashboard, calls, agent, providers, channels, settings. | 4 |
| [M6 · Phase 5 — Lightweight local models](M6-local-models/README.md) | Local profile with small models: French default, English supported. | 4 |
| [M7 · Docker, compose and deployment](M7-docker-deploy/README.md) | Containers and runbook usable on a Hetzner box behind Traefik. | 2 |
| [M8 · Acceptance, security and hardening](M8-acceptance/README.md) | Scenarios A-G with proofs, security greps, final adversarial audit. | 4 |
