# .project — plan, milestones, tickets

This folder is the single place where the work is planned and tracked.

- `milestones/<Mx-name>/README.md` — goal, gate, ticket table.
- `milestones/<Mx-name>/T-xxx-*.md` — one ticket: scope, acceptance, dependencies, status.
- Ticket `Type`: **pr** (delivered by a pull request) or **manual** (needs the user or a real environment: Slack workspace, API keys, hardware).
- Status values: `todo`, `in-progress`, `in-review`, `done`, `blocked`. `done` is set by the delivering PR.

## Rules

1. **Nothing is pushed to `main` directly.** Every change lands through a pull request (one bootstrap README commit on the empty repo was the only exception).
   Branch protection is enabled by the user in T-002: PR required, required approvals = 0, required status check `ci-ok` only, no force-push, linear history. Approvals must be 0 because author, reviewers and merger share one GitHub identity; the review gate is the APPROVE verdict comment.
2. One branch per ticket, created from the latest `main` **after its dependencies have merged** (no stacked PRs): `feat/t-xxx-slug` for `pr` tickets, `docs/t-xxx-slug` for evidence PRs of `manual` tickets. Conventional commits, in English. Docs for the user are in French; code, identifiers and commits in English.
3. **Plan validation:** this plan was challenged by adversarial Opus reviewers before any code was written. The rounds are logged in `plan-review.md`. Plan changes are PRs too.
4. **Bootstrap exception:** T-000, T-001 and T-002 merge before CI exists; for them the review loop alone gates the merge. Every other ticket depends on T-002, so CI (aggregate job `ci-ok`, the only required check) must be green.
5. **PR review loop (mandatory, before every merge):**
   1. Open the PR (template from T-004; until then, fill in scope, ticket, tests, risks). CI must run once it exists.
   2. Launch an *adversarial reviewer*: a fresh Opus agent given the diff, the ticket, and the relevant section of the build brief (so it can detect spec drift), never the author's reasoning. It tries to break the change: correctness, security, API-doc conformance, test gaps.
   3. The verdict is posted as a PR comment (auditable). `APPROVE` or `CHANGES_REQUESTED`. Only **high and medium** findings block; low findings become follow-up tickets in `.project/backlog/F-xxx-slug.md`. The author may rebut a finding with evidence; after 2 rounds of disagreement on the same finding, the user decides.
   4. On `CHANGES_REQUESTED`: fix, push, launch a **new** reviewer. After a rebase that changes code (not just regenerated `uv.lock`, `openapi.json`, `schema.d.ts`), review again. After 5 rounds without APPROVE, stop and report to the user.
   5. Merge by squash only when the last verdict is APPROVE and CI is green. Then delete the branch.
6. **Status tracking:** `todo` and `done` live in the ticket file (updated in the delivering PR); `in-progress` and `in-review` are tracked by branch/PR state.
7. **Hot files:** `openapi.json`, `admin/src/api/schema.d.ts` and `uv.lock` are never merged by hand: regenerate after rebase with `make regen`; once T-035 adds the client no-diff check, every backend route PR also regenerates `schema.d.ts`. Routers register through one registry file, so parallel tickets do not edit `api/main.py`. Merge one PR at a time in that area.
8. Respect the gates between milestones. A failed gate means stop and report. A NO on Q1 or Q2 of the Slack spike halts all further work; the user decides. M2 and M3 are offline work and start before the spike only if the user allows it (asked in T-000, recorded in `docs/decisions.md`); T-020 depends on T-000, and if the answer is no it also waits for T-012.
9. Before code that depends on Slack Calls API, LiveKit Agents, scalar-fastapi, OpenRouter, Ollama or Next.js static export: read the current official docs and record the URLs in `docs/`. Pin dependency versions.
10. No secrets in the repo; never log tokens, keys or transcripts; never disable TLS or signature checks.
11. At the end of each milestone, post a summary of at most ten lines to the user: what works, what fails, the decision to take.

## Execution model

The lead agent plans, opens PRs, runs review loops and merges. Implementation is delegated to parallel sub-agents on disjoint directories, each on its own ticket branch. Reviewers are always fresh agents, and the author never reviews its own PR.
