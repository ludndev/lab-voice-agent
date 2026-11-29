# F-003 Clarify .gitleaksignore wording in docs/ci.md

- Source: Review of the contributing guide PR
- Severity: low
- Status: todo

## Description
`docs/ci.md` does not say when a gitleaks finding may be ignored.

## Suggested fix
State that a fingerprint is added to `.gitleaksignore` only after the secret has been revoked.
