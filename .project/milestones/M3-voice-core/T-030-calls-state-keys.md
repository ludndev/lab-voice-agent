# T-030 — Call state machine, single-use join keys, dev-only `web` channel

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-023
- **Branch:** `feat/t-030-calls-state-keys`
- **Status:** done

## Scope
core/services/calls.py transitions (ringing/active/completed/missed/rejected/failed), single-use 5-min join key (hash only, 410 on reuse/expiry), and a no-op `web` channel adapter (dev/test only) so a call and its join_url can be created before any Slack adapter exists.

## Notes
Creates `voicelab/core/channels.py` (the `dict[str, Channel]` registry), see `docs/architecture.md`.

## Acceptance
Unit tests: state machine, key single-use/expiry, web channel.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
