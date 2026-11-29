# T-011 — Throwaway static /join test page + dev token script

- **Milestone:** M1 · Phase 0 — Slack Calls API spike (go/no-go)
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-005
- **Branch:** `feat/t-011-join-page-throwaway`
- **Status:** todo

## Scope
Plain static HTML in scripts/ using livekit-client (not Next.js; the real page is T-035), dev token script, HTTPS/mic requirement documented.

## Acceptance
Joining a test room from localhost works with mic permission.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
