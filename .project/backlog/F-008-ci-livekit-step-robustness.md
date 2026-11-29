# F-008 Make the CI LiveKit steps robust

- Source: Review of the LiveKit dev PR
- Severity: low
- Status: todo

## Description
The stop step can fail the job during cleanup, and `up --wait` has no explicit timeout.

## Suggested fix
Add `|| true` to the stop step and `--wait-timeout 120` to `up --wait` in `.github/workflows/ci.yml`.
