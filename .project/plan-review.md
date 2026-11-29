# Plan review log

## Round 1 — adversarial Opus reviewer: CHANGES_REQUESTED

17 findings (8 high, 6 medium, 3 low). All accepted and applied:

- Spike became a real Bolt Socket Mode app (T-010); added T-005 (dev LiveKit + HTTPS how-to) as a dependency of the spike and of the M3 gate.
- Makefile and CI skip stages whose directory does not exist; each ticket adds its own CI job (T-001, T-002).
- Agent-to-DB architecture decision moved into T-003 (default: config in dispatch metadata, agent writes the shared DB; internal endpoint needs user agreement).
- Gates fixed: D moved to M6, A checked via API in M4; evidence ticket T-083 added.
- T-000 added for the startup questions.
- PR rules hardened (branch protection, bootstrap exception, blocking severities, reviewer comments, no stacked PRs, rebase re-review, hot files).
- Manual tickets get an evidence-PR definition of done; T-082 is a `pr` ticket, deferred.
- Missing dependency edges, endpoint/page coverage (settings, channel users, purge job, failed status), single Next.js scaffold, risk notes (agent API drift, model downloads, TURN 443, single Socket Mode worker, startup sweep, local model quality) added.
- Docs language rule (French for user-facing docs) added.
