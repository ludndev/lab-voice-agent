# T-001 — Repo scaffold: uv project, Makefile, pre-commit, .env.example

- **Milestone:** M0 · Bootstrap & tooling
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** none
- **Branch:** `feat/t-001-repo-scaffold`
- **Status:** done

## Scope
backend/pyproject.toml + uv.lock (Python 3.12, deps pinned to current PyPI versions), Makefile with default `help` and grouped targets, .gitignore, .pre-commit-config.yaml (ruff, gitleaks, hygiene, local pyright hook; admin eslint hook added by T-035). The scaffold files already drafted locally (Makefile, pyproject, models, channel interface) land through the T-001/T-003 PRs, .env.example fully commented, package skeleton `voicelab/{api,agent,channels,core}`.

## Acceptance
Makefile and CI steps skip a stage whose directory does not exist yet (admin/, openapi script, Dockerfiles) so `make check` is green from day one. `make` prints grouped help; `make install lint typecheck test` pass; `pre-commit run --all-files` passes; no secret committed.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
