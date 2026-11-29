# T-050 — Admin shell, layout, navigation, auth screen on top of the T-035 scaffold

- **Milestone:** M5 · Phase 4 — Admin UI
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-023, T-035
- **Branch:** `feat/t-050-admin-shell-auth`
- **Status:** todo

## Scope
Tailwind layout, FR navigation, admin-key screen (sessionStorage, never localStorage), typed client usage. No second scaffold.

## Acceptance
`pnpm build` yields out/; `pnpm gen:api` no diff.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
