# T-010 — Spike Bolt Socket Mode app: /callme, call_rejected, DM path

- **Milestone:** M1 · Phase 0 — Slack Calls API spike (go/no-go)
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-002, T-003
- **Branch:** `feat/t-010-slack-spike-app`
- **Status:** done

## Scope
channels/slack/manifest.yaml (Socket Mode, /callme, call_rejected, scopes calls:read calls:write commands chat:write im:write users:read) and scripts/slack_spike.py: a small Bolt Socket Mode app with a /callme handler (calls.add + call block, in_channel fallback), a call_rejected listener, and a separate app-initiated DM path (Q4). Read current Slack docs first; URLs in docs/spike-slack-calls.md. Single worker only (no duplicate Socket Mode connections under --reload). join_url comes from PUBLIC_BASE_URL (public HTTPS).

## Acceptance
Offline tests with mocked WebClient and fixture payloads; manifest valid YAML; every one of the 6 questions has a code path that can answer it.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
