# M4 · Phase 3 — Slack complete

**Goal.** /callme, outbound calls, events, participant sync, allowlist.

**Gate.** Acceptance scenarios A, B, C (needs M1 gate passed).

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-040](T-040-slack-adapter.md) | Slack adapter implementing Channel (Bolt async, Socket Mode, HTTP option) | pr | T-012, T-031 | todo |
| [T-041](T-041-slack-callme.md) | /callme handler, in_channel fallback, allowlist, call_rejected | pr | T-040 | todo |
| [T-042](T-042-outbound-sync.md) | Outbound POST /v1/calls to DM + participant/end synchronisation | pr | T-041 | todo |
| [T-043](T-043-slack-acceptance.md) | Scenarios A, B, C on the real workspace | manual | T-042 | todo |
