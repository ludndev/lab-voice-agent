# F-001 Wrong `uv lock` command in contributing hot-files section

- Source: Review of the contributing guide PR
- Severity: low
- Status: todo

## Description
The hot-files section of `docs/contributing.md` says `uv lock`, which fails from the repo root (the project lives in `backend/`). The registry file is also not given with its full path.

## Suggested fix
Use `uv --directory backend lock`, or point to `make regen` once T-035 adds it (T-035 owns it). Write the registry file path in full.
