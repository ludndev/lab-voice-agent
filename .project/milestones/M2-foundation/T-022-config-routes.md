# T-022 — /v1/status, /v1/agent, /v1/providers GET/PUT (with preset), /v1/settings

- **Milestone:** M2 · Phase 1 — Foundation
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-021
- **Branch:** `feat/t-022-config-routes`
- **Status:** done

## Scope
Routes with stable camelCase operation_ids, summaries, tags, model examples. Provider config includes `preset`. GET /v1/settings (public URL, retention, version, channel status and allowlist) feeds the admin channels and settings pages. Keys only from env: expose key present/absent. Routers registered via the registry file.

## Acceptance
API tests via httpx.AsyncClient (auth, problem+json, validation).

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
