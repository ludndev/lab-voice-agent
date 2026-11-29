# T-060 — Local models compose overlay: Ollama + faster-whisper (Speaches) + Piper/Kokoro

- **Milestone:** M6 · Phase 5 — Lightweight local models
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-000, T-032, T-037
- **Branch:** `feat/t-060-local-stack`
- **Status:** todo

## Scope
deploy/docker-compose.local-models.yml, light defaults to verify against current docs (small tool-calling LLM quantised, whisper small int8 since base is weak in French, Piper fr_FR + en_US voice since Kokoro French is limited), configurable via LOCAL_LLM_MODEL, model pre-pull make target, CPU-friendly. This ticket asks the user for their hardware first. Quality and 3 s CPU target may fail: record honestly.

## Acceptance
Compose config valid in CI; boot on CPU verified by the user or a CI job; each endpoint answers an OpenAI-compatible request.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
