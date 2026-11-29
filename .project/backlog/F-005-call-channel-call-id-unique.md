# F-005 Unique call.channel_call_id per channel

- Source: Review of the shared-contracts PR
- Severity: low
- Status: todo

## Description
`mark_rejected` looks a call up by `channel_call_id`, but nothing guarantees uniqueness, so a duplicate could update the wrong call.

## Suggested fix
Add a unique constraint on (channel, channel_call_id).
