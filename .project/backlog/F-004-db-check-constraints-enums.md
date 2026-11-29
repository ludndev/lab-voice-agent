# F-004 Constrain call.status, transcript_turn.role, provider_config.kind

- Source: Review of the shared-contracts PR
- Severity: low
- Status: todo

## Description
These columns are free text, so an invalid value can be stored.

## Suggested fix
Add CHECK constraints or SQLAlchemy Enum types, with the matching Alembic migration (T-020).
