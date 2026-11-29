# M0 · Bootstrap & tooling

**Goal.** Repo skeleton, quality tooling and the PR workflow so every later change is gated.

**Gate.** CI green on an empty-but-valid project; PR template + review procedure merged.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-000](T-000-startup-questions.md) | Ask the user the brief's startup questions and record answers | manual | - | todo |
| [T-001](T-001-repo-scaffold.md) | Repo scaffold: uv project, Makefile, pre-commit, .env.example | pr | - | done |
| [T-002](T-002-ci-workflows.md) | GitHub Actions CI | pr | T-001 | todo |
| [T-003](T-003-shared-contracts.md) | Shared contracts: ORM models, Channel interface, architecture doc | pr | T-001, T-002 | todo |
| [T-004](T-004-pr-workflow.md) | PR template, contributing guide, adversarial review procedure | pr | T-001, T-002 | todo |
