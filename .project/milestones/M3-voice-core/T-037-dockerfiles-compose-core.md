# T-037 — Dockerfile.api (with admin build stage), Dockerfile.agent, compose api+agent+livekit, LiveKit webhook wiring

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-005, T-033, T-035
- **Branch:** `feat/t-037-dockerfiles-compose-core`
- **Status:** todo

## Scope
Multi-stage uv images: Dockerfile.api builds the Next.js export (pnpm build) and copies out/; Dockerfile.agent runs download-files for agent models; non-root, healthchecks, .dockerignore. Compose adds api and agent to the T-005 livekit service and wires LiveKit webhooks (livekit.yaml webhook url http://api:8000/webhooks/livekit + API key for signing); documents the host-run equivalent for `make dev`. Adds the docker CI job (changes-detection, feeds ci-ok) and owns `make up`/`make dev`.

## Acceptance
`docker compose config` valid and images build in CI; admin/join pages served from the api container; a signed sample webhook is accepted by the api; healthy verified in CI or by the user.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.

## Notes (hand-off from T-033, see `docs/agent-worker.md`)
- Run `python -m voicelab.agent.worker download-files` at image build (about 460 MB of turn-detector weights); without it the worker falls back to VAD turn detection.
- The agent image needs system `tzdata` for IANA names in `get_current_time` (UTC always works).
- Do not set `HTTPS_PROXY` / `HTTP_PROXY` for the agent service: the worker applies it to its `LIVEKIT_URL` connection too (HTTP 405 seen against a local server).
- One DNS query to 8.8.8.8 was seen from a new job process at startup in one of six calls: investigate in the agent image (egress, which library resolves, and whether it is needed).
- A dispatch sent before the worker has logged `registered worker` got "no servers available" and was lost: wait for the agent healthcheck (worker HTTP port 8081) before the API dispatches, and see the dispatch-retry note in T-031.
