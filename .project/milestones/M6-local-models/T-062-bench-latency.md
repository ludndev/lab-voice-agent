# T-062 — scripts/bench_latency.py comparative table

- **Milestone:** M6 · Phase 5 — Lightweight local models
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-032
- **Branch:** `feat/t-062-bench-latency`
- **Status:** done

## Scope
Owns `make bench`. Measure LLM first token, STT time, TTS first byte for cloud vs local; Markdown table output.

## Acceptance
Script runs against mock servers in tests.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
