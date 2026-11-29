# T-060 — Local models compose overlay: Ollama + faster-whisper (Speaches) + Piper/Kokoro

- **Milestone:** M6 · Phase 5 — Lightweight local models
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-032
- **Branch:** `feat/t-060-local-stack`
- **Status:** todo

## Scope
deploy/docker-compose.local-models.yml, light defaults (research and verify current: small tool-calling LLM ~1-3B quantised, whisper base/small int8, Piper fr_FR + en_US voice), model pre-pull make target, CPU-friendly.

## Acceptance
Stack boots on CPU; each endpoint answers an OpenAI-compatible request.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
