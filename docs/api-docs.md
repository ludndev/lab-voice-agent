# Documentation de l'API : OpenAPI et Scalar

Ce document décrit le schéma OpenAPI de l'API, la page de documentation interactive Scalar et le contrôle de fraîcheur de `openapi.json` (ticket T-023).

## Parcourir la documentation

| URL | Contenu |
| --- | --- |
| `GET /openapi.json` | Schéma OpenAPI 3.1 généré par FastAPI (`app.openapi()`). |
| `GET /scalar` | Documentation Scalar du schéma (`include_in_schema=False`, absente du schéma). |
| `/docs`, `/redoc` | Désactivées (`docs_url=None`, `redoc_url=None`) : `404`. |

Lancer l'API (`make dev-api`) puis ouvrir `http://localhost:8000/scalar`. Les dix opérations actuelles (`/healthz`, `/readyz` et les routes `/v1`) y sont listées par tag.

## S'authentifier dans Scalar

Le schéma déclare le schéma de sécurité `AdminBearer` (HTTP Bearer). Scalar le présélectionne (`preferredSecurityScheme`). Pour essayer une route `/v1` :

1. Ouvrir le panneau « Authentication » de la page.
2. Coller la valeur de `ADMIN_API_KEY` dans « Bearer Token ».
3. Utiliser « Test Request » sur une opération.

La clé n'est pas persistée (`persistAuth` désactivé) : elle disparaît au rechargement de la page. Elle ne quitte jamais le navigateur sauf pour l'appel vers l'API elle-même ; aucun proxy Scalar n'est utilisé.

### Conséquence : la documentation est publique

`GET /scalar` et `GET /openapi.json` n'exigent pas de clé : le schéma décrit l'API, il ne donne accès à aucune donnée. Toute personne qui atteint le serveur peut donc lire la liste des routes et des modèles. Les appels `/v1/*` exigent toujours la clé Bearer. Si cette description ne doit pas être publique, la restreindre au niveau du reverse proxy.

## Script Scalar épinglé

La bibliothèque `scalar-fastapi` charge par défaut `https://cdn.jsdelivr.net/npm/@scalar/api-reference` sans version : le script exécuté dans la page changerait à chaque publication. La page l'épingle donc :

- version exacte `1.78.1` (publiée le 2026-11-12, plus de deux semaines avant le choix) ;
- fichier `dist/browser/standalone.js`, identique octet pour octet à celui du paquet npm ;
- attribut `integrity="sha384-..."` et `crossorigin="anonymous"` (SRI) ajoutés par `voicelab/api/docs.py` ; la bibliothèque ne sait pas les produire, le code remplace donc la balise `<script>` et échoue bruyamment si le balisage de la bibliothèque change ;
- favicon en `data:` (le défaut chargerait une image d'un hôte tiers) et télémétrie Scalar désactivée ;
- polices Scalar désactivées (`with_default_fonts=False`, polices système à la place : les polices de `fonts.scalar.com` seraient chargées sans SRI), agent IA Scalar désactivé (`agent` avec `disabled`) et barre « Developer Tools » masquée (`show_developer_tools="never"`) : sur `localhost` ils peuvent contacter les serveurs de Scalar à l'usage (aucune requête à l'ouverture de la page).

### Ce que la page charge

Mesuré dans Chromium headless : `GET /scalar`, `GET /openapi.json` (même origine) et le script épinglé sur `cdn.jsdelivr.net`. Aucune autre requête : ni polices, ni image, ni télémétrie, ni proxy Scalar, ni envoi du schéma à un tiers. Les tests vérifient les options de configuration et que les seuls hôtes cités dans la page sont jsDelivr (script) et `www.w3.org` (espace de noms du favicon inline).

Mettre à jour : choisir une version publiée depuis plus de deux semaines, télécharger `standalone.js`, comparer avec le paquet npm, recalculer `openssl dgst -sha384 -binary standalone.js | openssl base64 -A`, puis modifier `SCALAR_VERSION` et `SCALAR_SRI` ensemble. Revérifier aussi `with_default_fonts` : scalar-fastapi 1.12.0 le documente comme obsolète et sans effet, mais Scalar 1.78.1 l'applique encore (un test l'exige) ; si une version plus récente l'ignore, retirer l'option et le test en vérifiant qu'aucune police n'est chargée depuis un hôte tiers.

L'application n'envoie aucun en-tête `Content-Security-Policy` (ni autre en-tête de sécurité) : rien ne bloque donc le script externe ni les scripts en ligne de Scalar. Si une politique CSP est ajoutée plus tard (reverse proxy compris), elle devra autoriser `cdn.jsdelivr.net` en `script-src` et les scripts en ligne de la page, ou servir le fichier épinglé depuis l'API.

## Régénérer `openapi.json`

`openapi.json` à la racine du dépôt est le contrat versionné. Il est produit par `scripts/export_openapi.py` :

```
make openapi        # écrit openapi.json
make openapi-check  # échoue (code 1) s'il est périmé ou absent, avec un résumé du diff
make regen          # tous les fichiers générés : openapi.json puis admin/src/api/schema.d.ts (gen-api)
```

Le script construit l'application avec des réglages fixés dans le code (aucun `.env`, aucun secret, SQLite en mémoire jamais ouverte) : ni base de données, ni migration, ni réseau. La sortie est déterministe : clés triées, indentation de 2 espaces, saut de ligne final, sans date ni chemin absolu ; `info.version` est la version du paquet `voicelab`. Il fonctionne depuis n'importe quel répertoire courant.

`make check` et le job `backend` de la CI exécutent `make openapi-check`. Les tests (`backend/tests/test_openapi.py`) vérifient en plus que le schéma servi par l'application est identique au fichier versionné.

### Ordre d'enregistrement (montage `StaticFiles`)

Le montage `StaticFiles` de l'admin (T-035, `voicelab.api.static.mount_static`) attrape tous les chemins : il est enregistré **après** les routeurs, sinon il masquerait `/scalar` et `/openapi.json`. `create_app` l'appelle après la boucle `include_router` et un test vérifie qu'il est la dernière route. Un montage ne figure pas dans l'OpenAPI. Détails : [admin-scaffold.md](admin-scaffold.md).

Les routes publiques (`/healthz`, `/readyz`) déclarent `security: []` dans le schéma : Les clients générés et le document OpenAPI en tiennent compte (pas de clé Bearer). Scalar, lui, ne le respecte pas tant que `preferredSecurityScheme` est défini : son bouton « Test Request » envoie la clé Bearer saisie même sur ces routes. La clé n'atteint que l'origine de l'API, aucun tiers ; mais une future route publique (join, webhook LiveKit) ne doit pas compter sur Scalar pour omettre la clé.

### Fichier à conflits

`openapi.json` ne se fusionne jamais à la main : après un rebase ou un conflit, le régénérer avec `make regen` et committer le résultat (règle 7 de `.project/README.md`). Une PR qui ajoute ou change une route doit inclure `openapi.json` régénéré.

## Règles vérifiées par les tests

- le document est un OpenAPI 3.1 valide (`openapi-spec-validator`, dépendance de développement) ;
- chaque `operationId` est unique et en camelCase ;
- chaque opération a un `summary` et un tag ;
- exactement les opérations publiques (`/healthz`, `/readyz`) ont `security: []` ;
- chaque opération `/v1` déclare `AdminBearer` et les réponses `401` et `422` en `application/problem+json` ;
- `/scalar` répond `200` en HTML, référence `/openapi.json` et le script épinglé avec son hachage ; `/docs` et `/redoc` répondent `404` ;
- deux exports consécutifs sont identiques octet pour octet ; l'export réussit sans environnement, sans réseau et sans base ; `--check` échoue sur un fichier modifié.

## Documentation consultée

- scalar-fastapi (PyPI) : https://pypi.org/project/scalar-fastapi/
- Intégration FastAPI de Scalar (signature de `get_scalar_api_reference`, `scalar_js_url`, `authentication`) : https://github.com/scalar/scalar/tree/main/integrations/fastapi
- Configuration de Scalar (`authentication.preferredSecurityScheme`, `persistAuth`, `telemetry`) : https://scalar.com/products/api-references/configuration
- Paquet npm `@scalar/api-reference` (versions, dates de publication) : https://www.npmjs.com/package/@scalar/api-reference
- FastAPI, personnaliser OpenAPI (`app.openapi()`) : https://fastapi.tiangolo.com/how-to/extending-openapi/
- Spécification OpenAPI 3.1 : https://spec.openapis.org/oas/v3.1.0
- openapi-spec-validator 0.9.0 (dépendance de développement, épinglée `>=0.9,<0.10`) : https://pypi.org/project/openapi-spec-validator/ ; elle valide les documents OpenAPI 3.0 et 3.1 et sert uniquement aux tests.
- Subresource Integrity : https://developer.mozilla.org/docs/Web/Security/Subresource_Integrity
