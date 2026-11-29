# admin

Pages statiques du laboratoire vocal (Next.js App Router, export statique) : `/admin/` et `/join/`. Servies par l'API (FastAPI, `StaticFiles`) sur la même origine : aucun serveur Node en production.

```bash
pnpm install --frozen-lockfile   # pnpm 12.21.0 via corepack (champ packageManager), Node >= 22
pnpm dev                         # http://localhost:3000 (API sur :8000 : renseigner apiBaseUrl dans public/config.json)
pnpm lint && pnpm typecheck && pnpm test
pnpm gen:api                     # régénère src/api/schema.d.ts depuis ../openapi.json (ne pas éditer à la main)
pnpm build                       # produit out/
```

Règles, contrat du client et pièges : [../docs/admin-scaffold.md](../docs/admin-scaffold.md). Depuis la racine : `make install`, `make dev-admin`, `make build-admin`, `make gen-api`, `make regen`.
