# F-021 Admin saves are last-write-wins across tabs

- Source: Review of PR #29 (T-052)
- Severity: low
- Status: todo

## Description
`PUT /v1/agent` and `PUT /v1/providers/{kind}` replace the whole record. Two tabs or two administrators editing at once silently overwrite each other.

## Suggested fix
Send the `updated_at` read with the form (`If-Unmodified-Since` or a body field) and answer 409 on mismatch, then show a French "modified elsewhere, reload" message.
