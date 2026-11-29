# F-016 Listener-registration test reads a Bolt private attribute

- Source: Review of the Slack spike PR (T-010)
- Severity: low
- Status: todo

## Description
`test_build_app_registers_callme_and_call_rejected` reads `app._async_listeners`, a private attribute that may change between Bolt versions.

## Suggested fix
Dispatch a fake request (slash command and call_rejected event) through the app and assert the handlers ran.
