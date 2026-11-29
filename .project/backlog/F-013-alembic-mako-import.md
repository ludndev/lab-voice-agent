# F-013 Alembic script.py.mako must import voicelab.core.models

- Source: Earlier plan review rounds
- Severity: low
- Status: done

## Description
Generated migrations that use `UTCDateTime` need `voicelab.core.models` imported. A note exists in T-020 but not as a tracked item.

## Suggested fix
Add the import to `script.py.mako` in T-020 and check a generated migration.
