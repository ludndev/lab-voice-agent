# T-000 — Ask the user the brief's startup questions and record answers

- **Milestone:** M0 · Bootstrap & tooling
- **Type:** manual  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** none
- **Branch:** `docs/t-000-startup-questions`
- **Status:** todo

## Scope
Ask at most 3 blocking questions now (Slack test workspace; OpenRouter key + model; public HTTPS option). Also ask, non-blocking, whether M2/M3 (offline work) may be built while the Phase 0 spike is still open; the default until answered is to wait, so only M0 and the offline parts of M1 proceed. Remaining questions are owned by tickets: T-032 asks the V1 STT/TTS provider, T-060 asks the hardware. Answers recorded in docs/decisions.md (no secrets).

## Acceptance
docs/decisions.md merged via PR; T-012, T-032, T-036, T-060 depend on the relevant answers.

## Definition of done
- Done by the user or in a real environment; delivered as an evidence PR (docs, screenshots, logs; no secrets).
- Evidence PR goes through the same review loop.
