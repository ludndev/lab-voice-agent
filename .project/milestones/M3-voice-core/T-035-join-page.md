# T-035 — Production /join page (Next.js static) with mic, level meter, mute, hangup, captions

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-031
- **Branch:** `feat/t-035-join-page`
- **Status:** todo

## Scope
Creates the single admin/ Next.js scaffold (export config, config.json, generated API client, lint/typecheck, CI job) plus the /join page; T-050 builds on it. Key consumed only on click.

## Acceptance
Page works from out/ without Node; key not consumed on load.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
