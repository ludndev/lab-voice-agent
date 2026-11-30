# F-022 Unsaved admin edits are lost when the session ends mid-edit

- Source: Review of PR #29 (T-052)
- Severity: low
- Status: todo

## Description
A 401 on a save returns to the login screen (by design) and the form state held in the page is discarded, including the text just typed (a long system prompt, for example).

## Suggested fix
Keep the unsaved form values in memory (not in storage) across the login screen and restore them after a new login.
