# M2 · Phase 1 — Foundation

**Goal.** FastAPI backbone: config, DB, auth, errors, status, agent/provider config, OpenAPI + Scalar. M2 and M3 are offline work: they start only if the user allows it in T-000 while the M1 go/no-go is open. A failed Q1/Q2 halts everything.

**Gate.** Scalar lists every foundation endpoint; CI green. Met by T-023: `/scalar` lists the 10 endpoints (checked in a headless browser) and `make openapi-check` runs in CI.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-020](T-020-config-db-alembic.md) | Settings (pydantic-settings), async SQLAlchemy, Alembic migrations, seed defaults | pr | T-000, T-003 | done |
| [T-021](T-021-app-auth-errors.md) | App factory, Bearer auth, problem+json errors, structlog, CORS, /healthz /readyz | pr | T-020 | done |
| [T-022](T-022-config-routes.md) | /v1/status, /v1/agent, /v1/providers GET/PUT (with preset), /v1/settings | pr | T-021 | done |
| [T-024](T-024-provider-test-route.md) | POST /v1/providers/{kind}/test (real LLM/STT/TTS probes) | pr | T-022 | done |
| [T-023](T-023-openapi-scalar.md) | OpenAPI export, Scalar docs, openapi freshness check | pr | T-022, T-024 | done |
