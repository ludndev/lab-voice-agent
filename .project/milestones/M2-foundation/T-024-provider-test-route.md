# T-024 — POST /v1/providers/{kind}/test (real LLM/STT/TTS probes)

- **Milestone:** M2 · Phase 1 — Foundation
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-022
- **Branch:** `feat/t-024-provider-test-route`
- **Status:** done

## Scope
Mini completion, sample transcription, short synthesis, latency in ms, stored as last_test; status endpoint reports last test.

## Acceptance
Tests with mocked HTTP endpoints; no key or text in logs.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
