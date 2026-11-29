# T-023 — OpenAPI export, Scalar docs, openapi freshness check

- **Milestone:** M2 · Phase 1 — Foundation
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-022, T-024
- **Branch:** `feat/t-023-openapi-scalar`
- **Status:** done

## Scope
/openapi.json, /scalar (include_in_schema=False), scripts/export_openapi.py with --check, openapi.json at repo root; adds the openapi CI job. Rule: openapi.json and schema.d.ts are regenerated after every rebase, never merged by hand.

## Acceptance
Scalar lists all endpoints; `make openapi-check` fails when stale.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
