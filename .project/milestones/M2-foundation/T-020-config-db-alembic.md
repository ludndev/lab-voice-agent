# T-020 — Settings (pydantic-settings), async SQLAlchemy, Alembic migrations, seed defaults

- **Milestone:** M2 · Phase 1 — Foundation
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-000, T-003
- **Branch:** `feat/t-020-config-db-alembic`
- **Status:** done

## Scope
core/config.py with all env vars of the prompt plus TRANSCRIPT_RETENTION_DAYS (and a test that .env.example and Settings stay in sync), core/db.py (SQLite default, Postgres via DATABASE_URL), initial migration, seed of agent_profile and provider_config.

## Notes
The `UTCDateTime` column type must be importable from generated migrations: add `import voicelab.core.models` to `alembic/script.py.mako` (or a `render_item` hook in `env.py`). The engine must also enable `PRAGMA foreign_keys=ON`, WAL and `busy_timeout` on every SQLite connection.

## Acceptance
Migration up/down tested on SQLite; settings tests; no secret in logs.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
