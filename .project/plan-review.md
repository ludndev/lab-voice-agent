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

## Round 2 — fresh adversarial Opus reviewer: CHANGES_REQUESTED

Round-1 fixes verified present. 11 new findings, all accepted:

- Go/no-go semantics aligned with the brief: a NO on Q1/Q2 halts everything; Q3-Q6 only adjust scope; the user is asked in T-000 whether M2/M3 may start before the spike.
- Required-check trap: path-filtered jobs would block PRs. CI now uses job-level conditions and one always-running aggregate job `ci-ok`.
- Bootstrap exception narrowed to T-000..T-002; T-003, T-004, T-005, T-010 depend on T-002.
- StaticFiles mount moved into T-035 so /join is served by the API origin in M3; api/agent Dockerfiles and compose moved to M3 (T-037); T-060 no longer depends on M7; M7 only adds the admin build stage (T-070) and Traefik/hardening (T-071).
- Dev-only `web` channel added (T-030) so POST /v1/calls works before the Slack adapter.
- Users route moved to T-040 (T-051 depends on it); `preset` field exists since T-022.
- Oversized tickets split: T-022/T-024, T-030/T-039, T-035/T-038.
- Spike page served over public HTTPS; join_url from PUBLIC_BASE_URL.
- Smaller gaps: live captions source, retention env var, .env.example sync test, `blocked` status for T-082, `.project/backlog/` for follow-ups, pyright and eslint hooks, ownership of startup questions 4 and 5, scaffold lands through T-001/T-003.

## Round 3 — fresh adversarial Opus reviewer on PR #1: CHANGES_REQUESTED

1 high, 4 medium, 5 low. All accepted:

- Circular dependency fixed: the admin build stage and docker CI job moved into T-037 (T-070 removed); T-053 depends on T-037.
- LiveKit webhook wiring added to T-037; T-039 depends on T-032 (config resolver); T-011 depends on T-010 and its phone/HTTPS check moved to T-012.
- Branch protection: 0 required approvals, `ci-ok` only (single GitHub identity would deadlock otherwise).
- T-063 (scenario D) depends on the admin pages.
- Makefile targets assigned to tickets; T-000 has at most 3 blocking questions; `make regen` added.

## Round 4 — fresh adversarial Opus reviewer on PR #1: CHANGES_REQUESTED (2 medium)

Accepted and applied: exact branch-protection wording in T-002 and README rule 1 (0 approvals, `ci-ok` only); bench comparison table owned by T-063 (depends on T-036, T-062); T-020 depends on T-000; broken index links fixed; agent language follows `agent_profile.language`; T-040 fills the Slack field of `/v1/status`. T-037 stays one ticket but may be split if its review stalls.
