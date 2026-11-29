# T-050 — Admin scaffold, static export config, generated API client, auth screen

- **Milestone:** M5 · Phase 4 — Admin UI
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-023, T-035
- **Branch:** `feat/t-050-admin-scaffold-client`
- **Status:** todo

## Scope
Next.js App Router, strict TS, Tailwind, output export, config.json, openapi-typescript + openapi-fetch, sessionStorage key.

## Acceptance
`pnpm build` yields out/; `pnpm gen:api` no diff.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
