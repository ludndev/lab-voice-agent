# F-017 `.env` lookup and relative SQLite path depend on the working directory

- Source: PR #12 review
- Severity: low
- Status: todo

## Description
`Settings` reads `../.env` and `.env`, and the default `sqlite+aiosqlite:///./data/voicelab.db` is relative, so both depend on the current directory. Docker has no `.env` file.

## Suggested fix
Anchor the env file and the default database path on the backend directory or the repository root, or document the required working directory.
