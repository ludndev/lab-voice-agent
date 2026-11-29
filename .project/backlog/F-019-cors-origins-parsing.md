# F-019 CORS_ORIGINS parsing edge cases

- Source: PR #12 review
- Severity: low
- Status: todo

## Description
A JSON-looking `CORS_ORIGINS` (for example `["https://a"]`) is split on commas into junk values, and an empty value cannot clear a non-empty default (`env_ignore_empty`).

## Suggested fix
Reject values containing brackets with a clear error, or document the plain comma-separated format.
