# T-041 — /callme handler, in_channel fallback, allowlist, call_rejected

- **Milestone:** M4 · Phase 3 — Slack complete
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-040
- **Branch:** `feat/t-041-slack-callme`
- **Status:** todo

## Scope
Ack <3s, create call, post card or respond in_channel, polite refusal for non-allowed users, rejected status. link_shared handled only if the spike shows it is needed.

## Acceptance
Handler tests with fixtures.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
