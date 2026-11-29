# Socle de l'API : application, authentification, erreurs, logs, santé

Ce document décrit `voicelab.api` (`main`, `registry`, `auth`, `errors`, `health`, `middleware`, `deps`) et `voicelab.core.logs` (ticket T-021). La configuration et la base sont décrites dans [backend-foundation.md](backend-foundation.md), les décisions générales dans [architecture.md](architecture.md).

## Application

- `create_app(settings=None)` construit l'application ; elle est sans effet de bord global autre que la configuration des logs (idempotente), donc on peut l'appeler plusieurs fois (tests). Il n'y a **pas** de `app = create_app()` au niveau du module : l'import ne doit pas lire la configuration. La **seule** commande de lancement prise en charge est `voicelab-api` (fonction `run()`) : un `uvicorn ...` brut activerait le journal d'accès d'uvicorn, qui affiche la query string (`GET /healthz?token=...`), donc d'éventuels secrets. `voicelab-api` lit `API_HOST` (défaut `0.0.0.0`, toutes les interfaces : prévu pour un conteneur derrière le proxy), `API_PORT` (défaut `8000` ; une valeur non entière arrête le démarrage avec le message `API_PORT must be an integer port number`) et `API_RELOAD` (rechargement automatique, actif uniquement si la valeur est exactement `1`) ; `make dev-api` appelle `voicelab-api` avec `API_RELOAD=1`, donc le développement passe par le même chemin de code que la production (logs structlog, pas de journal d'accès uvicorn).
- `docs_url=None` et `redoc_url=None` : la documentation interactive est Scalar sur `/scalar` (voir [api-docs.md](api-docs.md)). `GET /openapi.json` reste disponible.
- Cycle de vie (`lifespan`) : migrations Alembic via `asyncio.to_thread(run_migrations, url)`, création du moteur et de la fabrique de sessions (`app.state.engine`, `app.state.session_factory`), `seed_defaults`, puis `engine.dispose()` à l'arrêt. Le client `httpx.ASGITransport` ne lance pas le lifespan : les tests l'ouvrent avec `app.router.lifespan_context(app)`.
- CORS : seulement les origines de `CORS_ORIGINS`, méthodes et en-têtes explicites (`Authorization`, `Content-Type`), sans cookies. Liste vide : aucun middleware CORS. `*` est refusé au démarrage.
- `operation_id` : `generate_operation_id` convertit le nom du handler en camelCase (`list_calls` devient `listCalls`) ; une route peut aussi fixer son `operation_id` explicitement. Chaque route porte `summary`, `tags` et des exemples de modèles.

## Registre des routeurs

`voicelab/api/registry.py` contient `ROUTERS`, que `create_app` parcourt dans l'ordre. Un ticket ajoute une ligne et ne touche pas à `main.py`. Les routes `/v1/*` se déclarent avec `voicelab.api.auth.v1_router(tags=[...])` : le préfixe `/v1`, la dépendance `require_admin` et les réponses `401`/`422` en problem+json sont appliqués d'office. Les exceptions publiques (`POST /v1/calls/{id}/join`, `POST /webhooks/livekit`) utilisent un `APIRouter` ordinaire, explicitement, dans leur ticket. Un test vérifie que toute opération `/v1` de l'OpenAPI déclare le schéma de sécurité.

Le montage `StaticFiles` de l'admin n'est pas un routeur : `voicelab.api.static.mount_static(app, settings)` (T-035, voir [admin-scaffold.md](admin-scaffold.md)) est appelée par `create_app` après tous les routeurs (le montage `/` capture tous les chemins, il doit rester le dernier).

## Authentification

`require_admin` s'appuie sur `HTTPBearer(auto_error=False, scheme_name="AdminBearer")` : le schéma `AdminBearer` (`type: http`, `scheme: bearer`) apparaît dans `components.securitySchemes` et chaque opération `/v1` porte `security: [{AdminBearer: []}]`, ce qui permet à Scalar de proposer l'authentification. `auto_error=False` pour produire notre réponse problem+json plutôt que celle de FastAPI. La clé est comparée à `ADMIN_API_KEY` avec `secrets.compare_digest` sur des octets (temps constant, pas d'erreur sur des caractères non ASCII). Absente ou invalide : `401`, `code: unauthorized`, en-tête `WWW-Authenticate: Bearer`. La clé n'est jamais loguée (le middleware ne journalise ni en-têtes ni query string).

## Erreurs (RFC 9457)

Toute erreur est un `application/problem+json` avec `type` (`urn:voicelab:problem:<code>`), `title`, `status`, `detail`, `instance` (chemin de la requête) et l'extension `code`. Les codes sont des constantes dans `errors.ErrorCode` : `bad_request`, `unauthorized`, `forbidden`, `not_found`, `method_not_allowed`, `conflict`, `validation_error`, `too_many_requests`, `internal_error`, `service_unavailable`, `http_error` (statut sans code dédié).

- `HTTPException` (y compris les 404/405 de Starlette) : code déduit du statut.
- Validation (`422`) : liste `errors` avec seulement `loc`, `msg`, `type` ; jamais `input` ni `ctx`, donc la valeur envoyée n'est pas renvoyée.
- Exception inattendue (`500`) : détail générique, aucune trace ni message. Elle est traitée par `RequestLogMiddleware` et non par un gestionnaire `Exception` de Starlette : ce dernier s'exécute à l'extérieur de tous les middlewares, après la fin du contexte, et la réponse n'aurait ni `request_id` dans les logs, ni `X-Request-ID`, ni en-têtes CORS. Le middleware journalise `unhandled_exception` (avec la trace, expurgée) puis renvoie lui-même le problem+json 500, sans relancer l'exception. Si la réponse a déjà commencé (flux, tâche de fond), l'exception est relancée et uvicorn la journalise à son tour (deux lignes d'erreur dans ce seul cas) ; le statut réellement envoyé au client reste dans `http_request`, avec `error: true` ; une requête annulée par le client est journalisée avec le statut `499`.
- Chemins inconnus : un chemin `/v1/...` inexistant renvoie `404` sans authentification, et une URL avec une barre oblique finale en trop répond `307` avant l'authentification (redirection du routeur). Le fait de pouvoir énumérer les routes est accepté : aucune donnée n'est exposée.
- Erreur métier : `raise ApiError(409, "already_exists", "Détail lisible.")`. Le code est choisi par l'appelant ; réutiliser `ErrorCode` quand il existe.
- OpenAPI : `ProblemDetail` est déclaré pour `401` et `422` des routes `/v1`, sous le type de média `application/problem+json` (FastAPI le range par défaut sous `application/json` : `main._use_problem_media_type` le déplace).

## Logs

`voicelab.core.logs.configure_logging(app_env)` : structlog avec intégration `logging` standard, une ligne JSON par évènement sur stdout (les logs de bibliothèques passent par le même formateur). Horodatage ISO 8601 UTC (`timestamp`), `level`, `logger`. Niveau : `DEBUG` pour `voicelab` en `dev`, `INFO` sinon (racine à `INFO`) ; `httpx` et `httpcore` sont limités à `WARNING` (ils journalisent des URL complètes).

- Contexte (contextvars) : `request_id` est lié par `RequestLogMiddleware` (middleware ASGI pur, car `BaseHTTPMiddleware` ne propage pas les contextvars) et renvoyé dans l'en-tête `X-Request-ID`. `bind_call_id(call_id)` ajoute `call_id` à toutes les lignes de la requête ou de la tâche courante.
- Le middleware journalise `http_request` avec `method`, `path` (sans query string), `status`, `error`, `duration_ms`. `uvicorn.run` est lancé avec `access_log=False` et `log_config=None` (sinon la query string serait journalisée), y compris avec `make dev-api`.
- Expurgation : `redact_processor` remplace par `[REDACTED]` la valeur des clés `authorization`, `cookie`, `token`, `api_key`, `secret`, `password`, `transcript`, `text` (mots entiers séparés par `_`, récursif dans dicts et listes) et toute chaîne ressemblant à `Bearer ...`, `xox?-...`, `xapp-...`, `utilisateur:mot_de_passe@` dans une URL, y compris dans les tracebacks. Limite acceptée : un secret sans préfixe reconnaissable placé dans un message libre (par exemple dans le message d'une exception) n'est pas détecté ; ne jamais passer de transcription ou de clé en texte libre.

## Santé

- `GET /healthz` : processus vivant, sans authentification ni dépendance. Opération `getHealth` ; `HEAD` est accepté (hors schéma).
- `GET /readyz` : sans authentification, vérifie la base (`SELECT 1`) et LiveKit (chaque vérification est limitée à 2 s avec `asyncio.wait_for`, les deux en parallèle ; GET HTTP sur `LIVEKIT_URL`, `ws://` converti en `http://` et `wss://` en `https://` ; toute réponse HTTP compte comme joignable). `200 {"status": "ready", "checks": {...}}` ou `503 {"status": "not_ready", "checks": {"database": "ok|fail", "livekit": "ok|fail"}}`. Seuls des statuts sont renvoyés ; les logs contiennent le nom de la classe d'exception, jamais son message (qui peut contenir une URL avec identifiants). Opération `getReadiness` ; `HEAD` est accepté (hors schéma). Les tests remplacent la sonde et la session via `app.dependency_overrides` (`get_livekit_probe`, `get_db_session`).
- Le 503 est un JSON de statut (`ReadyResponse`) et non un problem+json : les sondes d'orchestration lisent le détail par dépendance.

Les routes de configuration (T-022) sont décrites dans [api-routes.md](api-routes.md).

## Sources

- FastAPI, lifespan : https://fastapi.tiangolo.com/advanced/events/
- FastAPI, gestionnaires d'exceptions (`StarletteHTTPException`, `RequestValidationError`) : https://fastapi.tiangolo.com/tutorial/handling-errors/
- FastAPI, `HTTPBearer` et `securitySchemes` : https://fastapi.tiangolo.com/reference/security/
- FastAPI, `docs_url`, `redoc_url`, `openapi_url` : https://fastapi.tiangolo.com/how-to/configure-swagger-ui/
- FastAPI, `operation_id` et `generate_unique_id_function` : https://fastapi.tiangolo.com/advanced/path-operation-advanced-configuration/
- RFC 9457, problem details : https://www.rfc-editor.org/rfc/rfc9457.html
- structlog, intégration `logging` (processeurs, `JSONRenderer`, `TimeStamper`) : https://www.structlog.org/en/stable/standard-library.html
- structlog, contextvars : https://www.structlog.org/en/stable/contextvars.html
- structlog, API : https://www.structlog.org/en/stable/api.html
- Starlette, `CORSMiddleware` et middlewares ASGI purs : https://www.starlette.dev/middleware/
- httpx, `ASGITransport` (le lifespan n'est pas exécuté) : https://www.python-httpx.org/advanced/transports/
- pytest-asyncio, configuration : https://pytest-asyncio.readthedocs.io/en/stable/reference/configuration.html
