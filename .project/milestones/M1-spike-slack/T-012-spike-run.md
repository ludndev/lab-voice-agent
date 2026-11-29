# T-012 — Run the spike on the user's workspace and document the 6 answers

- **Milestone:** M1 · Phase 0 — Slack Calls API spike (go/no-go)
- **Type:** manual  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-000, T-010, T-011
- **Branch:** `docs/t-012-spike-run`
- **Status:** todo

## Scope
USER ACTION: create the Slack app from the manifest, provide tokens, run `make slack-spike`. Also verify the throwaway join page over public HTTPS from a phone. Record answers 1-6 with screenshots in docs/spike-slack-calls.md.

## Acceptance
Q1 and Q2 YES => proceed. A NO on Q1 or Q2 halts all further work and is reported; the user decides what follows. Q3-Q6 only adjust scope as the prompt defines.

## Definition of done
- Done by the user or in a real environment; delivered as an evidence PR (docs, screenshots, logs; no secrets).
- Evidence PR goes through the same review loop.
