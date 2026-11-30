# M3 · Phase 2 — Voice without Slack

**Goal.** End-to-end voice: calls service, LiveKit, agent worker, provider factory, join flow, transcripts, metrics.

**Gate.** A 2-minute coherent French conversation from the /join page, latencies recorded.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-030](T-030-calls-state-keys.md) | Call state machine, single-use join keys, dev-only `web` channel | pr | T-023 | done |
| [T-039](T-039-livekit-integration.md) | LiveKit room/token/dispatch, 60s missed timer, room cleanup, startup sweep | pr | T-030, T-032 | done |
| [T-031](T-031-calls-routes-webhooks.md) | POST/GET /v1/calls, hangup, join, transcript delete, LiveKit webhook | pr | T-030, T-039 | done |
| [T-032](T-032-provider-factory.md) | Provider factory (OpenAI-compatible LLM/STT/TTS) with runtime config reload | pr | T-000, T-022 | done |
| [T-033](T-033-agent-worker.md) | LiveKit agent worker: AgentSession, tools, greeting, session end | pr | T-031, T-032 | done |
| [T-034](T-034-transcripts-metrics.md) | Persist transcript turns and per-turn latency metrics | pr | T-033, T-031 | done |
| [T-035](T-035-admin-scaffold.md) | Single Next.js scaffold: static export, config.json, API client, lint/typecheck, CI job, StaticFiles mount | pr | T-023 | done |
| [T-038](T-038-join-page.md) | Production /join page: mic, level meter, mute, hangup, captions | pr | T-031, T-035 | todo |
| [T-037](T-037-dockerfiles-compose-core.md) | Dockerfile.api (with admin build stage), Dockerfile.agent, compose api+agent+livekit, LiveKit webhook wiring | pr | T-005, T-033, T-035 | todo |
| [T-036](T-036-voice-e2e.md) | 2-minute voice acceptance run (cloud-start) | manual | T-000, T-005, T-033, T-034, T-037, T-038 | todo |

**Open dependency.** T-060 needs the owner's answer on the V1 cloud STT/TTS provider (see `docs/providers.md`); T-032 sets no STT/TTS default until then; the T-033 worker is provider-agnostic (everything comes from the dispatch metadata).
