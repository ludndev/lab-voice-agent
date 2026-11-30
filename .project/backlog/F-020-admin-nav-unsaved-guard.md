# F-020 Admin navigation links are not guarded against unsaved edits

- Source: Review of PR #29 (T-052)
- Severity: low
- Status: todo

## Description
The agent and provider forms warn with `beforeunload` only. Clicking a link of the admin navigation (client-side App Router navigation) discards unsaved edits without a prompt.

## Suggested fix
Share a "dirty" flag through a small context read by the shell and confirm before following a navigation link (or keep drafts in memory across pages).
