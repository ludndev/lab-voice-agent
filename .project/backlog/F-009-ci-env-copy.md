# F-009 Replace cp -n with an explicit existence test in ci.yml

- Source: Review of the LiveKit dev PR
- Severity: low
- Status: todo

## Description
`cp -n` behaviour and exit status vary between implementations.

## Suggested fix
Use `[ -f .env ] || cp .env.example .env`.
