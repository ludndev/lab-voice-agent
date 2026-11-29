# T-034 — Persist transcript turns and per-turn latency metrics

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-033, T-031
- **Branch:** `feat/t-034-transcripts-metrics`
- **Status:** todo

## Scope
transcript_turn + call_event latency (STT/LLM first token/TTS first byte, interruptions); transcript retention (TRANSCRIPT_RETENTION_DAYS) plus purge job.

## Acceptance
Turns and metrics visible via GET /v1/calls/{id}.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
