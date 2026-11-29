# Admin : coque, navigation et connexion (T-050)

Ce document complète [admin-scaffold.md](admin-scaffold.md). Il décrit la coque de l'administration (`/admin/`), l'écran de clé d'administration et la gestion des erreurs de l'API. Les pages de contenu arrivent avec T-051 (tableau de bord, appels) et T-052 (agent, providers, canaux, paramètres).

## Structure

- `src/app/admin/layout.tsx` : composant serveur (export statique) qui monte `AuthProvider` puis `AdminGate`. `/join/` reste en dehors : page publique, sans clé.
- `src/components/admin-shell.tsx` : `AdminGate` affiche un état neutre « Chargement… » tant que la clé n'est pas connue, l'écran de connexion si l'utilisateur est anonyme, sinon la coque : lien d'évitement « Aller au contenu » (premier élément focalisable), `header` (nom et bouton « Se déconnecter »), `nav` (`aria-label="Administration"`, `aria-current="page"` sur la page courante) et `main#contenu`. Sur téléphone la navigation passe sous l'en-tête (barre en haut qui se replie sur plusieurs lignes) ; à partir de `md` c'est une colonne à gauche.
- Pages : `/admin/` (T-051), `/admin/calls/` (T-051), `/admin/calls/detail/?id=` (T-051, lit `id` par `useSearchParams` dans un `Suspense`, « Identifiant manquant » sinon), `/admin/agent/`, `/admin/providers/`, `/admin/channels/`, `/admin/settings/` (T-052). Chaque page est un gabarit français qui nomme le ticket qui la remplira.
- Thème : variables CSS dans `globals.css` (`--background`, `--surface`, `--accent`, `--danger`...) redéfinies sous `@media (prefers-color-scheme: dark)`, exposées à Tailwind par `@theme inline`. Aucun interrupteur, police système, anneau de focus visible (`:focus-visible`).

## Authentification

- `src/lib/auth.ts` : contrôleur sans dépendance à React (`createAuthController`), donc testable sous Node. États `loading`, `anonymous`, `authenticated` ; `init()` (restaure la clé depuis `sessionStorage`), `login(clé)`, `logout()`. `src/components/auth-provider.tsx` l'expose par `useSyncExternalStore` : `useAuth()` renvoie `{ status, notice, login, logout }`. Le rendu serveur et la première hydratation sont toujours `loading` : aucun flash de contenu.
- `login` appelle `checkAdminKey` (`src/lib/api.ts`) : `GET /v1/status` avec le client typé et `Authorization: Bearer`. 200 : la clé est stockée (mémoire + `sessionStorage`, jamais `localStorage`). 401 : message « Clé d'administration refusée. » sans écho de la clé. Erreur réseau : « Impossible de joindre l'API... » (message distinct). 5xx : message serveur. Le champ est vidé après un refus.
- Le client (`createApiClient`) n'ajoute `Authorization` qu'aux requêtes dont l'origine est celle de `apiBaseUrl` (chaîne vide : origine de la page). Tout 401 reçu sur une requête portant la clé efface la clé et ramène à l'écran de connexion avec le message « L'API a refusé la clé d'administration : reconnectez-vous. ».
- Formulaire : `label` lié, `type="password"`, `autocomplete="off"`, bouton « Se connecter », région `role="alert"` toujours présente (annonce des erreurs), `aria-invalid` après un refus.

## Erreurs de l'API

`src/lib/problem.ts` convertit une réponse `application/problem+json` (`title`, `detail`, `code`) en message français. Le texte du serveur n'est jamais affiché : les messages viennent d'une table fixe indexée par `code` puis par statut HTTP. Seul un `code` ayant la forme d'un identifiant (`[a-z][a-z0-9_]*`) est repris, en texte brut. Les composants rendent ces chaînes comme texte React, jamais comme HTML.

Le bundle contient le nom de l'en-tête `Authorization` (code du client) mais aucune clé ni `localStorage` : `grep -r localStorage admin/out` ne renvoie rien.

## Tests

- `pnpm test` (vitest, environnement Node, aucune bibliothèque de test DOM : la logique est dans des modules purs) : détenteur de clé, contrôleur d'authentification (restauration, connexion, déconnexion, 401 à l'exécution, `localStorage` jamais écrit), portée du Bearer, `checkAdminKey`, correspondance problem+json, logique de l'état actif, et `eslint-rules.test.ts` qui exécute ESLint sur des fragments pour prouver que `localStorage` est interdit sous cinq écritures.
- Test de bout en bout manuel (non committé, Playwright n'est pas une dépendance du projet) : API servant `admin/out/` avec `ADMIN_API_KEY` (32 caractères ou plus) et `ADMIN_DIST_DIR`, puis Chromium sans interface : écran de connexion sur `/admin/`, mauvaise clé (erreur, clé non répétée), réseau coupé (message distinct), bonne clé (coque, `aria-current`, `lang="fr"`, `localStorage` vide, clé dans `sessionStorage`), rechargement conservant la session, `/admin/calls/detail/` sans `id`, lien d'évitement premier dans l'ordre de tabulation, déconnexion, thème sombre, absence de défilement horizontal à 390 px.

## Sources lues avant le code

- Next.js, `useSearchParams` (Suspense obligatoire pour une page prérendue) : https://nextjs.org/docs/app/api-reference/functions/use-search-params
- Next.js, `usePathname` : https://nextjs.org/docs/app/api-reference/functions/use-pathname
- Next.js, export statique : https://nextjs.org/docs/app/guides/static-exports
- Tailwind CSS, mode sombre (`prefers-color-scheme` par défaut) : https://tailwindcss.com/docs/dark-mode
- WAI-ARIA APG, régions de repère (`nav`, `main`, libellés) : https://www.w3.org/WAI/ARIA/apg/practices/landmark-regions/
- WCAG, technique G1 (lien d'évitement) : https://www.w3.org/WAI/WCAG22/Techniques/general/G1
- React, `<form>` (`onSubmit`, `action`, `useActionState`) : https://react.dev/reference/react-dom/components/form
- openapi-fetch, middleware : https://openapi-ts.dev/openapi-fetch/middleware-auth
