# T-010 — Slack manifest and spike script (calls.add + call card)

- **Milestone:** M1 · Phase 0 — Slack Calls API spike (go/no-go)
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-001
- **Branch:** `feat/t-010-slack-manifest-spike-script`
- **Status:** todo

## Scope
channels/slack/manifest.yaml (Socket Mode, /callme, call_rejected, scopes calls:read calls:write commands chat:write im:write users:read), scripts/slack_spike.py, docs for the consulted Slack URLs. Read current Slack docs before coding.

## Acceptance
Script runs offline against a mocked WebClient in tests; manifest validates as YAML; URLs consulted listed in docs/spike-slack-calls.md.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
