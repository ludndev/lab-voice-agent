# F-010 Docker Hub anonymous pull rate limits may flake CI

- Source: Review of the LiveKit dev PR
- Severity: low
- Status: todo

## Description
CI pulls images anonymously; shared runner IPs can hit the rate limit and fail randomly.

## Suggested fix
Log in to Docker Hub in the workflow (secret-based) or use a registry mirror.
