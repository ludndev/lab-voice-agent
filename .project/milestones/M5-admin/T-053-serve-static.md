# T-053 — Verify admin served from the api container + optional Playwright smoke test

- **Milestone:** M5 · Phase 4 — Admin UI
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-037, T-051, T-052
- **Branch:** `feat/t-053-serve-static`
- **Status:** todo

## Scope
Verify the StaticFiles mount serves all admin pages, trailingSlash routes, optional Playwright smoke on out/.

## Acceptance
No request to a Next server; pages load from the API container.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
