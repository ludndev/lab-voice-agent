# T-011 — Throwaway static /join test page + dev token script

- **Milestone:** M1 · Phase 0 — Slack Calls API spike (go/no-go)
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-005
- **Branch:** `feat/t-011-join-page-throwaway`
- **Status:** todo

## Scope
Plain static HTML in scripts/ using livekit-client (not Next.js; the real page is T-038), dev token script, served through the T-005 tunnel/Traefik on public HTTPS (Slack clients and mobile must reach it); slack_spike.py sets join_url to that public address.

## Acceptance
Joining a test room from the public HTTPS URL works with mic permission, including from a phone.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
