# T-036 — 2-minute voice acceptance run (cloud-start)

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** manual  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-033, T-034, T-035
- **Branch:** `ops/t-036-voice-e2e`
- **Status:** todo

## Scope
USER ACTION: supply OpenRouter key + STT/TTS provider + HTTPS; run a 2-min French call; record latency table in docs/.

## Acceptance
Coherent call, latencies logged vs targets (<=1.5 s cloud).

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
