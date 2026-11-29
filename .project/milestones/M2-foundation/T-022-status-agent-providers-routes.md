# T-022 — /v1/status, /v1/agent, /v1/providers (+test)

- **Milestone:** M2 · Phase 1 — Foundation
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-021
- **Branch:** `feat/t-022-status-agent-providers-routes`
- **Status:** todo

## Scope
Routes with stable camelCase operation_ids, summaries, tags, model examples. Also GET /v1/settings (public URL, retention, version, channel status and allowlist) feeding the admin channels and settings pages. Provider test endpoint performs real LLM/STT/TTS calls with latency, stores last_test. Keys only from env: expose key present/absent.

## Acceptance
API tests via httpx.AsyncClient; provider tests use respx-style mocks.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
