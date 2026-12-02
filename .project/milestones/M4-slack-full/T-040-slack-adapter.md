# T-040 — Slack adapter implementing Channel (Bolt async, Socket Mode, HTTP option)

- **Milestone:** M4 · Phase 3 — Slack complete
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-012, T-031
- **Branch:** `feat/t-040-slack-adapter`
- **Status:** done

## Scope
channels/slack/: calls.add/update/end, participants add/remove, call block, DM open, retries, user search, fills the Slack connection field of /v1/status, and the GET /v1/channels/{channel}/users route; permanent Slack error sets call to failed with an explicit event. Single worker for Socket Mode.

## Acceptance
WebClient mocked; fixtures for payloads; no network in tests.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
