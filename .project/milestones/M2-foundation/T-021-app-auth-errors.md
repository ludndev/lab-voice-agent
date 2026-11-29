# T-021 — App factory, Bearer auth, problem+json errors, structlog, CORS, /healthz /readyz

- **Milestone:** M2 · Phase 1 — Foundation
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-020
- **Branch:** `feat/t-021-app-auth-errors`
- **Status:** done

## Scope
api/main.py (docs_url/redoc_url None), HTTP Bearer security scheme, RFC 9457 errors with stable codes, JSON logs with call_id correlation, redaction of secrets/transcripts.

## Notes
Also creates `voicelab/api/registry.py` (the `ROUTERS` list that `main.py` iterates, StaticFiles mount kept last), see `docs/architecture.md`.

## Acceptance
401 on bad key; problem+json shape tested; logs never contain tokens.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
