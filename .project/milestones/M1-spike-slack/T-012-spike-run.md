# T-012 — Run the spike on the user's workspace and document the 6 answers

- **Milestone:** M1 · Phase 0 — Slack Calls API spike (go/no-go)
- **Type:** manual  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-010, T-011
- **Branch:** `ops/t-012-spike-run`
- **Status:** todo

## Scope
USER ACTION: create the Slack app from the manifest, provide tokens, run `make slack-spike`. Record answers 1-6 with screenshots in docs/spike-slack-calls.md.

## Acceptance
Q1 and Q2 YES => proceed. Any NO => stop and report. Q3-Q6 adjust scope as the prompt defines.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
