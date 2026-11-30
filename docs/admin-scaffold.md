# Admin : squelette Next.js statique (T-035)

Le dossier `admin/` contient l'interface web : pages `/admin/` (administration) et `/join/` (rejoindre un appel). Next.js produit un **export statique** (`admin/out/`) que l'API FastAPI sert elle-même, sur la même origine : pas de serveur Node, pas de CORS, pas de cookie. Spécification : `docs/spec/build-brief.md`, sections 8 et 9.

## Règles de l'export statique

`admin/next.config.mjs` fixe `output: 'export'`, `trailingSlash: true` (`/admin/` devient `out/admin/index.html`), `images: { unoptimized: true }` et **aucun `basePath`**.

Interdit (le build échoue ou le montage statique ne peut pas le servir) : routes API (`route.ts` dynamiques), Server Actions, middleware/proxy, cookies serveur, `redirects`/`rewrites`/`headers` dans la config, `next/image` optimisé, routes dynamiques sans `generateStaticParams`. Pour passer un identifiant à une page, utiliser un paramètre de requête (`/admin/calls/?id=...`), lu côté client.

Autres règles : thème clair/sombre automatique (`prefers-color-scheme`, aucun interrupteur), police système, pas de bibliothèque d'UI lourde, formulaires accessibles, interface en français, aucun suivi (la télémétrie de Next est coupée dans les scripts `dev` et `build`), aucun secret dans le bundle.

## Configuration à l'exécution : `config.json`

`public/config.json` est copié tel quel dans `out/config.json` : `{ "apiBaseUrl": "" }`. Une chaîne vide signifie « même origine » (cas normal : l'API sert les pages). On peut le modifier sur le serveur sans reconstruire (admin hébergé ailleurs : `"apiBaseUrl": "https://api.exemple.org"`, avec `CORS_ORIGINS` côté API). `src/lib/config.ts` le charge une fois (`loadConfig`), le valide et retombe sur « même origine » s'il est absent ou invalide. Il est public : jamais de secret dedans.

## Client d'API typé

- `pnpm gen:api` exécute `openapi-typescript ../openapi.json -o src/api/schema.d.ts`. Sortie déterministe, committée. La CI régénère puis échoue sur `git diff --exit-code -- src/api/schema.d.ts` : une PR qui change une route backend doit relancer `make regen`.
- `src/lib/api.ts` crée le client `openapi-fetch` (`getApiClient()`, asynchrone car `baseUrl` vient de `config.json`) avec un middleware `Authorization: Bearer <clé>`.
- La clé admin est tenue par un petit détenteur en mémoire (`getAdminKey`, `setAdminKey`, `clearAdminKey`), recopié dans `sessionStorage` (vidé à la fermeture de l'onglet) pour survivre à un rechargement. **Jamais `localStorage`** : une règle ESLint l'interdit (`localStorage`, `window.`, `globalThis.` et `self.localStorage`, vérifié par `src/lib/eslint-rules.test.ts`). `pnpm lint` échoue au moindre avertissement (`--max-warnings=0`), règles `jsx-a11y` comprises. Tous les accès au stockage sont sous `try/catch` (stockage bloqué : la clé reste en mémoire). L'écran de connexion et la gestion de session sont décrits dans [admin-shell.md](admin-shell.md) (T-050).
- `src/lib/api.typecheck.ts` est un test de compilation (inclus dans `pnpm typecheck`) : appels réels à `getStatus` et `listProviders`, et deux `@ts-expect-error` (chemin inconnu, `kind` invalide). Un changement incompatible du contrat casse `tsc`.
- Tests unitaires (vitest, environnement node, sans jsdom) : `src/lib/*.test.ts` pour la configuration et le détenteur de clé. vitest est justifié par ces tests légers ; `pnpm test`.

## Service par l'API (`backend/src/voicelab/api/static.py`)

`create_app` appelle `mount_static(app, settings)` **après** tous les routeurs : le montage `/` attrape tous les chemins, donc `/v1`, `/openapi.json`, `/scalar`, `/healthz` et `/readyz` ne sont jamais masqués (un test vérifie que c'est la dernière route). Un montage n'apparaît pas dans l'OpenAPI.

- Répertoire : variable `ADMIN_DIST_DIR`, par défaut `admin/out` à la racine du dépôt. L'image Docker (T-037) la fixera sur le dossier où elle copie `out/`.
- Absent (pas de `index.html`) : pas de montage et un seul avertissement `admin_static_missing` (sans secret) ; l'API démarre quand même.
- `StaticFiles(html=True)` : `/` sert la page d'accueil, `/admin/` et `/join/` leur `index.html`, `/admin` redirige (307) vers `/admin/`.
- Chemin inconnu : `404`, avec la page `404.html` de l'export si elle existe (HTML), sinon `application/problem+json` (`code: not_found`). Exception : tout chemin sous `/v1` inconnu répond toujours en problem+json, jamais en HTML.
- Fichiers hors du répertoire (`..`, `%2e%2e`) : refusés ; pas de listing de dossier ; `HEAD` accepté ; `POST` sur une page : `405`.
- Cache : `Cache-Control: no-cache` pour le HTML et `config.json` ; `public, max-age=31536000, immutable` pour `_next/static/` (fichiers à empreinte).

## Versions retenues

Vérifiées sur le registre npm le 2026-11-29 ; toutes ont au moins deux semaines et sont épinglées exactement (pas de `^` ni `~`). pnpm : `packageManager: pnpm@12.21.0` (corepack, `pnpm/action-setup` avec `package_json_file`). Node `>=22`.

| Paquet | Version | Remarque |
| --- | --- | --- |
| next | 16.4.6 | App Router, Turbopack, export statique |
| react, react-dom | 19.3.1 | |
| typescript | 6.0.3 | voir ci-dessous (pas 7.x) |
| tailwindcss, @tailwindcss/postcss | 4.3.5 | plugin PostCSS, `@import "tailwindcss"` |
| postcss | 8.5.33 | |
| eslint | 10.15.0 | config plate ; Next 16.4 gère ESLint 10 |
| eslint-config-next | 16.4.6 | `core-web-vitals` + `typescript` |
| openapi-typescript | 7.13.0 | |
| openapi-fetch | 0.17.0 | |
| vitest | 5.1.0 | 5.1.1 et 5.1.2 ont moins de deux semaines |
| @types/node | 22.20.5 | aligné sur Node 22 |
| @types/react, @types/react-dom | 19.3.0 | |
| livekit-client | 2.24.1 | T-038, page `/join/` (voir [join-page.md](join-page.md)) |

**TypeScript 6.0.3 et non 7.0.2** : `typescript-eslint` (8.x, dont dépend `eslint-config-next`) déclare `typescript <6.1.0`, et la documentation Next indique que TypeScript 7 installé directement comme `typescript` fait échouer le chargement de la configuration ESLint. On reprendra TypeScript 7 quand `typescript-eslint` le supportera.

**ESLint 10** : la documentation Next précise qu'`eslint-config-next` supporte ESLint 9 et 10 (depuis 16.4.0). `pnpm peers check` signale pourtant `eslint-plugin-import`, `eslint-plugin-jsx-a11y` et `eslint-plugin-react` (leurs peers n'incluent pas encore ESLint 10) et `openapi-typescript` (peer `typescript ^5.x`) : simples avertissements, `pnpm lint`, `typecheck` et `gen:api` fonctionnent. `livekit-client` (2.24.1) a été ajouté par T-038 : voir [join-page.md](join-page.md).

## CSP future

Les pages exportées par Next contiennent des scripts en ligne (amorçage et données RSC). Une future politique `Content-Security-Policy` devra donc autoriser ces scripts par empreintes (hashes) ou par `'unsafe-inline'` ; `script-src 'self'` seul casserait les pages.

## Commandes

`make install`, `make dev-admin`, `make build-admin`, `make gen-api`, `make test-admin`, `make lint` (ruff, ESLint, tsc), `make regen` (`openapi.json` puis `schema.d.ts`). Le hook pre-commit `admin-lint` lance `pnpm --dir admin lint` quand des fichiers de `admin/` changent ; il est ignoré avec un message tant que `admin/node_modules` est absent (la CI le lint dans le job `admin`).

## Sources

- Next.js, exports statiques : https://nextjs.org/docs/app/guides/static-exports
- Next.js, ESLint (config plate, ESLint 10, TypeScript 7) : https://nextjs.org/docs/app/api-reference/config/eslint
- Tailwind CSS avec Next.js : https://tailwindcss.com/docs/installation/framework-guides/nextjs
- openapi-fetch : https://openapi-ts.dev/openapi-fetch/ et https://openapi-ts.dev/openapi-fetch/middleware-auth
- openapi-typescript : https://openapi-ts.dev/introduction
- Coque d'administration (T-050) : voir les sources de [admin-shell.md](admin-shell.md)
- Starlette, `StaticFiles` : https://www.starlette.io/staticfiles/
