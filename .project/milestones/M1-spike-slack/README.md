# M1 · Phase 0 — Slack Calls API spike (go/no-go)

**Goal.** Prove against the real Slack workspace that a call card appears and its join_url opens in the browser.

**Gate.** Questions 1 and 2 of the build prompt answered YES with evidence. Otherwise STOP and report to the user.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-005](T-005-livekit-dev.md) | Dev LiveKit server, make livekit-dev, tunnel/HTTPS how-to | pr | T-002 | done |
| [T-010](T-010-slack-spike-app.md) | Spike Bolt Socket Mode app: /callme, call_rejected, DM path | pr | T-002, T-003 | done |
| [T-011](T-011-join-page-throwaway.md) | Throwaway static /join test page + dev token script | pr | T-005, T-010 | done |
| [T-012](T-012-spike-run.md) | Run the spike on the user's workspace and document the 6 answers | manual | T-000, T-010, T-011 | todo |
