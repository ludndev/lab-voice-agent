# .project — plan, milestones, tickets

This folder is the single place where the work is planned and tracked.

- `milestones/<Mx-name>/README.md` — goal, gate, ticket table.
- `milestones/<Mx-name>/T-xxx-*.md` — one ticket: scope, acceptance, dependencies, status.
- Ticket `Type`: **pr** (delivered by a pull request) or **manual** (needs the user or a real environment: Slack workspace, API keys, hardware).
- Status values: `todo`, `in-progress`, `in-review`, `done`, `blocked`. A ticket's status is updated in the same PR that delivers it.

## Rules

1. **Nothing is pushed to `main` directly.** Every change lands through a pull request (one bootstrap commit on an empty repo was the only exception).
2. One branch per ticket (`feat/t-xxx-slug`), created from the latest `main`. Conventional commits, in English.
3. **Plan validation:** this plan was challenged by an adversarial Opus reviewer before any code was written (see `plan-review.md`). Plan changes are PRs too.
4. **PR review loop (mandatory, before every merge):**
   1. Open the PR (template in `.github/pull_request_template.md`); CI must run.
   2. Launch an *adversarial reviewer* (fresh Opus agent, given only the diff and the ticket, not the author's reasoning). It tries to break the change: correctness, security, API-doc conformance, test gaps, spec drift.
   3. Verdict is `APPROVE` or `CHANGES_REQUESTED` with findings. On `CHANGES_REQUESTED`, fix, push, and re-run a **new** reviewer. Repeat until `APPROVE` and CI green. After 5 rounds without approval, stop and report to the user.
   4. Merge by squash, then delete the branch and mark the ticket `done`.
5. Respect the gates between milestones. A failed gate means stop and report, not work around. M1 (Slack spike) needs the user's workspace; later Slack work stays blocked until its gate is answered.
6. Before code that depends on Slack Calls API, LiveKit Agents, scalar-fastapi, OpenRouter, Ollama or Next.js static export: read the current official docs and record the URLs in `docs/`.
7. No secrets in the repo; never log tokens, keys or transcripts; never disable TLS or signature checks.

## Execution model

The lead agent plans, opens PRs, runs review loops and merges. Implementation is delegated to parallel sub-agents on disjoint directories. Each sub-agent works on its own ticket branch. Reviewers are always fresh agents.
