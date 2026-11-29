# F-018 BACKEND_DIR only works from the source tree

- Source: PR #12 review
- Severity: low
- Status: todo

## Description
`core/migrations.py` computes `BACKEND_DIR` as `parents[3]`, which only holds when running from the source tree, not from an installed wheel.

## Suggested fix
In T-037, copy `alembic.ini` and `alembic/` into the api image next to `src/`, or ship them as package data.
