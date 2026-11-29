# M2 · Phase 1 — Foundation

**Goal.** FastAPI backbone: config, DB, auth, errors, status, agent/provider config, OpenAPI + Scalar. M2 and M3 are buildable offline while the M1 go/no-go is still open (user agrees by approving this plan); if Q1 or Q2 fails, M4 is dropped.

**Gate.** Scalar lists every foundation endpoint; CI green.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-020](T-020-config-db-alembic.md) | Settings (pydantic-settings), async SQLAlchemy, Alembic migrations, seed defaults | pr | T-003 | todo |
| [T-021](T-021-app-auth-errors.md) | App factory, Bearer auth, problem+json errors, structlog, CORS, /healthz /readyz | pr | T-020 | todo |
| [T-022](T-022-status-agent-providers-routes.md) | /v1/status, /v1/agent, /v1/providers (+test) | pr | T-021 | todo |
| [T-023](T-023-openapi-scalar.md) | OpenAPI export, Scalar docs, openapi freshness check | pr | T-022 | todo |
