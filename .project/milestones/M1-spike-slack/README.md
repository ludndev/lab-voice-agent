# M1 · Phase 0 — Slack Calls API spike (go/no-go)

**Goal.** Prove against the real Slack workspace that a call card appears and its join_url opens in the browser.

**Gate.** Questions 1 and 2 of the build prompt answered YES with evidence. Otherwise STOP and report to the user.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-010](T-010-slack-manifest-spike-script.md) | Slack manifest and spike script (calls.add + call card) | pr | T-001 | todo |
| [T-011](T-011-join-page-minimal.md) | Minimal /join page wired to a LiveKit test room | pr | T-010 | todo |
| [T-012](T-012-spike-run.md) | Run the spike on the user's workspace and document the 6 answers | manual | T-010, T-011 | todo |
