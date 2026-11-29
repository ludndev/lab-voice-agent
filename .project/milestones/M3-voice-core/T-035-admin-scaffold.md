# T-035 — Single Next.js scaffold: static export, config.json, API client, lint/typecheck, CI job, StaticFiles mount

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-023
- **Branch:** `feat/t-035-admin-scaffold`
- **Status:** done

## Scope
admin/ with App Router, strict TS, Tailwind, output export, trailingSlash, config.json, openapi-typescript + openapi-fetch, eslint (+ pre-commit hook), admin CI job; owns `make gen-api`, `make build-admin` and a `make regen` target (openapi + client). FastAPI mounts out/ with StaticFiles last (after all API routes) so /join and /admin are served by the API origin.

## Acceptance
`pnpm build` yields out/; `pnpm gen:api` no diff; API serves an index page from out/.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
