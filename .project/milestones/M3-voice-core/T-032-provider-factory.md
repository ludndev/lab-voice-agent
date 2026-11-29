# T-032 — Provider factory (OpenAI-compatible LLM/STT/TTS) with runtime config reload

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-000, T-022
- **Branch:** `feat/t-032-provider-factory`
- **Status:** todo

## Scope
core/providers: build LiveKit LLM/STT/TTS objects from provider_config + env; admin values override env, keys env-only; re-read per call. Verify what OpenRouter really offers; this ticket asks the user for the V1 STT/TTS provider and documents it.

## Acceptance
Factory tests for cloud-start, local, mixed presets.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
