# M5 · Phase 4 — Admin UI

**Goal.** Static Next.js admin: dashboard, calls, agent, providers, channels, settings.

**Gate.** Scenarios D, E, F.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-050](T-050-admin-scaffold-client.md) | Admin scaffold, static export config, generated API client, auth screen | pr | T-023, T-035 | todo |
| [T-051](T-051-admin-dashboard-calls.md) | Dashboard, calls list and detail pages | pr | T-050, T-034 | todo |
| [T-052](T-052-admin-config-pages.md) | Agent, providers, channels, settings pages | pr | T-050 | todo |
| [T-053](T-053-serve-static.md) | Serve admin out/ from FastAPI (StaticFiles last) + Playwright smoke test | pr | T-051, T-052 | todo |
