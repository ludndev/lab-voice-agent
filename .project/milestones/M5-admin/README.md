# M5 · Phase 4 — Admin UI

**Goal.** Static Next.js admin: dashboard, calls, agent, providers, channels, settings.

**Gate.** Scenarios E and F (D is proven in M6 once Ollama exists, and by a mock endpoint test in T-061).

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-050](T-050-admin-shell-auth.md) | Admin shell, layout, navigation, auth screen on top of the T-035 scaffold | pr | T-035 | done |
| [T-051](T-051-admin-dashboard-calls.md) | Dashboard, calls list and detail pages | pr | T-050, T-034, T-040 | todo |
| [T-052](T-052-admin-config-pages.md) | Agent, providers, channels, settings pages | pr | T-050 | done |
| [T-053](T-053-serve-static.md) | Verify admin served from the api container + optional Playwright smoke test | pr | T-037, T-051, T-052 | todo |
