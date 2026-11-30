# Admin : pages de configuration (T-052)

Ce document complète [admin-shell.md](admin-shell.md). Il décrit les pages `/admin/agent/`, `/admin/providers/`, `/admin/channels/` et `/admin/settings/`, les routes de l'API qu'elles utilisent, l'affichage des erreurs et l'accessibilité. Toutes les pages sont des composants client (export statique : pas de Server Action), en français, thème clair ou sombre automatique.

## Pages et routes

| Page | Routes (client typé `openapi-fetch`) | Écriture |
| --- | --- | --- |
| Agent | `GET` et `PUT /v1/agent` | oui |
| Providers | `GET /v1/providers`, `PUT /v1/providers/{kind}`, `POST /v1/providers/{kind}/test` | oui (par carte) |
| Canaux | `GET /v1/status` (liste `channels`), `GET /v1/settings` | non |
| Paramètres | `GET /v1/settings`, `GET /v1/status` | non |

### Agent

Formulaire lié au profil : nom, langue (`fr` ou `en`), prompt système (compteur de caractères, borne 20000), message d'accueil (borne 1000), durée maximale (30 à 3600 s, avec l'équivalent en minutes), outils (cases à cocher, liste issue de l'énumération `AgentTool` du schéma généré : `Record<AgentTool, ...>` ne compile plus si l'API ajoute un outil). Boutons « Enregistrer » et « Annuler les modifications ». Un encadré rappelle que les changements s'appliquent **aux prochains appels** (le worker relit le profil au début de chaque appel) et que le prompt est transmis tel quel au modèle.

### Providers

Trois cartes (LLM, STT, TTS) construites depuis `listProviders`. Chaque carte : preset (cloud, local, mixte, personnalisé) avec une explication française, `base_url`, modèle, voix (TTS seulement), « Enregistrer » (PUT) et « Annuler ». Sous le formulaire :

- **Valeurs utilisées par l'agent** : le champ `effective` de l'API, en lecture seule. Les adresses par défaut d'un preset (Ollama, Speaches) ne sont pas codées dans l'interface : c'est le serveur qui les résout (voir [providers.md](providers.md)), l'administrateur voit donc ce que l'agent utilisera vraiment.
- **Clé d'API** : badge texte « Clé présente » ou « Clé absente » et le nom exact de la variable (`LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY`). La clé vit dans l'environnement du serveur ; aucun champ de clé n'existe, l'API n'en accepte pas et n'en renvoie jamais.
- **Test de connexion** : bouton « Tester » (`POST .../test`) : durée totale en ms, premier jeton (LLM) ou premier octet audio (TTS), succès ou échec, erreur assainie fournie par l'API, horodatage du dernier test. Le test porte sur la configuration **enregistrée** (la page le rappelle quand le formulaire est modifié). Le bouton est `aria-disabled` pendant le test (il garde le focus) et un second clic n'envoie rien ; un 409 (test déjà en cours) est expliqué en français.
- Le champ `warning` de l'API (par exemple preset `local` écrasé par un `LLM_BASE_URL` distant) s'affiche en tête de carte, `role="alert"`.

La validation côté client reprend les règles du serveur (`http` ou `https`, pas d'identifiants, de paramètres ni de fragment dans l'URL ; 500 caractères ; modèle 200 ; voix 100 et réservée au TTS ; pas de caractères de contrôle ou invisibles). Le serveur reste l'autorité.

### Canaux

Pour chaque canal de `/v1/status` : nom, badge d'état en texte (« Connecté », « Déconnecté », « Non configuré ou inconnu ») et détail. Liste vide (aucun adaptateur démarré) : message explicatif. Puis la présence (booléens) de `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_SIGNING_SECRET`, la liste `SLACK_ALLOWED_USER_IDS` en lecture seule (liste vide : personne n'est autorisé) et le rappel de l'installation de Slack en six étapes, avec les chemins des documents du dépôt en texte (`docs/spike-slack-calls.md`, `backend/src/voicelab/channels/slack/manifest.yaml`). La page ne dépend pas de la future route de recherche d'utilisateurs.

### Paramètres

Lecture seule : URL publique, URL publique de LiveKit, rétention des transcriptions (0 = conservation sans limite, expliqué), version, environnement, résumé de l'état (base de données, LiveKit, durée de fonctionnement) et lien vers le tableau de bord. Un bouton « Copier » par URL, avec confirmation polie (`role="status"`) et message si le presse-papiers est refusé. Aucune valeur secrète n'existe dans cette réponse.

### Ce qui est en lecture seule, et pourquoi

Les variables d'environnement (liste d'autorisation Slack, URL publiques, rétention, clés) ne se modifient pas depuis l'interface : l'API ne propose pas de route d'écriture et une clé ne doit pas transiter par le navigateur ni la base. La page l'indique là où l'on pourrait chercher à les changer.

## Erreurs

- Aucun texte du serveur n'est affiché (même règle que `problem.ts`) : les messages viennent de tables françaises fixes. `src/lib/request.ts` ramène un 422 à une liste `{champ, type}` ; le champ vient de `loc` (`["body", champ]`) et n'est utilisé que s'il figure dans la liste blanche du formulaire (`Set`), le `type` de validation choisit un message général (`Map`), sinon un message propre au champ. Un `loc` ou un `type` comme `__proto__` ou `constructor` est donc inoffensif. Un champ inconnu donne l'erreur de formulaire « Les données envoyées ne sont pas valides. ».
- Texte venant de l'API et affiché malgré tout (erreur assainie d'un test, `detail`, `warning`, détail d'un canal) : caractères de contrôle retirés, longueur bornée, rendu en nœud texte React.
- Après un envoi refusé : message d'erreur de formulaire (`role="alert"`) et focus sur le premier champ invalide, dans l'ordre du formulaire. Taper dans un champ efface son message.
- Un 401 sur une requête ramène à l'écran de connexion (contrôleur d'authentification inchangé).

## Accessibilité

- `Field` relie `label`, description, compteur et erreur au contrôle (`aria-describedby`, `aria-invalid`) ; les cases à cocher sont dans un `fieldset` avec `legend`. Le message d'erreur est précédé du texte masqué « Erreur : ».
- Zones vivantes toujours présentes dans la page (`role="status"` poli, `role="alert"` assertif) pour « Enregistrement… », « Profil enregistré », résultat d'un test, confirmation de copie.
- Les boutons occupés ou inactifs utilisent `aria-disabled` (ils restent focalisables) ; l'état n'est jamais porté par la seule couleur (badges avec texte et symbole).
- Garde de modifications non enregistrées : `beforeunload` n'est installé que lorsque le formulaire est modifié (comparaison avec la dernière valeur enregistrée, outils comparés comme ensemble). Limite : le clic sur un lien de la navigation interne n'est pas intercepté (App Router).
- Nouveaux jetons de couleur `--success` et `--warning` (clair `#166534` et `#92400e`, sombre `#6ee7a0` et `#fbbf24`) : rapports de contraste mesurés sur `--background` / `--surface` : succès 7,1 / 6,3 (clair), 12,5 / 11,2 (sombre) ; avertissement 7,1 / 6,3 (clair), 11,5 / 10,4 (sombre). Bordures de champ : `--field` (voir admin-shell.md).
- Chaque page a son `<title>` (métadonnées de la page serveur).

## Enregistrement et modifications en cours

- Une modification tapée pendant qu'un enregistrement est en vol n'est jamais perdue : à la réponse, la dernière valeur enregistrée est mise à jour, mais les champs ne sont remplacés par la réponse que si rien n'a changé depuis l'envoi (`valuesAfterSave`). Sinon le formulaire reste modifié (marqueur et garde `beforeunload` conservés) et le prochain enregistrement envoie la modification.
- Après un enregistrement de provider réussi, le résultat du dernier test et son message sont effacés (ils décrivaient l'ancienne configuration). Un résultat que l'API n'a pas stocké (« result not stored » : configuration changée pendant le test) n'est pas promu en « Dernier test ».
- La voix d'un provider LLM ou STT (valeur héritée, champ non affiché) n'est ni validée ni envoyée. La durée maximale est comparée comme un nombre (`0600` égale `600`).

## Limites connues

- Deux onglets (ou deux administrateurs) : le dernier enregistrement l'emporte, sans détection de conflit (le `PUT` remplace tout le profil).
- Session expirée pendant une modification : un 401 ramène à l'écran de connexion et les valeurs saisies non enregistrées sont perdues.
- Les liens de la navigation interne ne sont pas gardés contre les modifications non enregistrées (seul `beforeunload` l'est).

Ces points sont suivis dans `.project/backlog/` (F-020 à F-022).

## Blocs partagés

`src/components/ui/form.tsx` (`Field`, `FieldGroup`, `Button`), `src/components/ui/feedback.tsx` (`Badge`, `ActionStatus`, `Notice`, `ResourceView`, `CopyButton`), `src/lib/hooks.ts` (`useResource` : chargement, erreur, relance, annulation au démontage, sûr sous StrictMode ; `usePut` / `useRequest` : un envoi à la fois ; `useUnsavedGuard`, dont la logique est dans `src/lib/runner.ts`, testée sous Node), `src/lib/request.ts` (résultat typé), `src/lib/fields.ts`, `agent-form.ts`, `provider-form.ts`, `channels.ts`, `format.ts` (logique pure, testée par vitest). Aucune dépendance ajoutée.

## Tests

- `pnpm test` : validation des champs (bornes, points de code), conversion formulaire et modèle d'API, suivi des modifications, correspondance des erreurs 422 (champs hors liste blanche, noms hérités de `Object.prototype`), tables `Map`, formats.
- Test de bout en bout dans un vrai navigateur, **hors CI** : `uv --directory backend run python ../scripts/e2e_admin_pages.py [--build] [--keep-artifacts dossier]`. Il lance un faux serveur compatible OpenAI (aiohttp : `/ok/v1`, `/deny/v1` en 401, `/slow/v1` lent), l'API réelle (`voicelab-api`, SQLite temporaire migrée par Alembic, clé admin aléatoire, fausses clés de providers dans l'environnement, `ADMIN_DIST_DIR=admin/out`) et le pilote `scripts/e2e_admin_pages.mjs` (Chromium sans interface via Playwright, `--no-sandbox`, `/opt/node-tools` par défaut). Il vérifie la connexion, la persistance de l'agent (relue par l'API et après rechargement), la garde `beforeunload`, les erreurs de champ et le focus, un 422 simulé, les providers (sauvegarde, valeurs `effective`, URL invalides, test réussi avec durées, échec 401, port fermé, test lent avec état en cours et 409 réel, avertissement), l'absence des fausses clés partout (DOM, champs, stockage, réponses), les canaux et paramètres, le presse-papiers, la navigation au clavier, des contrôles à la main façon axe (noms, références, repères, contraste des textes et des bordures de champ, en clair et en sombre), l'absence de défilement horizontal à 320 et 390 px, l'absence de requête hors de l'origine de l'API, un 401 qui déconnecte, et la liste vide des messages de console. Tout ce qu'il démarre est arrêté à la fin.
- Contrôle du build : `grep -r localStorage admin/out`, clés et hôtes externes : rien.

## Sources lues avant le code

- React, `<form>`, actions et `onSubmit` (export statique : pas de Server Action) : https://react.dev/reference/react-dom/components/form
- React, `useEffect` (nettoyage, StrictMode) : https://react.dev/reference/react/useEffect
- WAI-ARIA APG, formulaires (étiquettes, descriptions, erreurs) : https://www.w3.org/WAI/ARIA/apg/practices/forms/
- WAI, tutoriel formulaires, validation : https://www.w3.org/WAI/tutorials/forms/validation/
- WCAG, technique ARIA19 (`role="alert"`) et ARIA22 (`role="status"`) : https://www.w3.org/WAI/WCAG22/Techniques/aria/ARIA19 et https://www.w3.org/WAI/WCAG22/Techniques/aria/ARIA22
- openapi-fetch (`PUT` avec corps typé, `params.path`) : https://openapi-ts.dev/openapi-fetch/
- Next.js, export statique : https://nextjs.org/docs/app/guides/static-exports
- MDN, `beforeunload` : https://developer.mozilla.org/en-US/docs/Web/API/Window/beforeunload_event
