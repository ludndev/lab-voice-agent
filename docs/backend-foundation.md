# Fondations du backend : configuration, base de données, migrations

Ce document décrit `voicelab.core.config`, `voicelab.core.db`, `voicelab.core.migrations` et `voicelab.core.seed` (ticket T-020). Les décisions générales (SQLite en WAL, seul `api` migre, `UTCDateTime`) sont dans [architecture.md](architecture.md).

## Configuration

`Settings` (pydantic-settings) expose une variable par entrée de `.env.example`. Un test vérifie que les deux restent synchronisés, y compris pour les variables facultatives commentées (`LIVEKIT_NODE_IP`).

- Lecture : variables d'environnement, puis `../.env` et `.env`. Les valeurs vides sont ignorées (la valeur par défaut s'applique).
- Listes (`CORS_ORIGINS`, `SLACK_ALLOWED_USER_IDS`) : chaînes séparées par des virgules, sans JSON.
- Secrets en `SecretStr` : jamais affichés par `repr`. `DATABASE_URL` (mot de passe Postgres possible) est aussi un `SecretStr` ; `Settings.get_database_url()` renvoie la vraie valeur. `postgres://` et `postgresql://` sont convertis en `postgresql+asyncpg://`, tout autre schéma non pris en charge est refusé. Les erreurs de validation n'affichent jamais les valeurs saisies (`hide_input_in_errors`).
- Clé présente ou absente : `Settings.provider_key_present("llm" | "stt" | "tts")`.
- En `APP_ENV=prod`, le démarrage est refusé si : `ADMIN_API_KEY=change-me` ou de moins de 32 caractères, clé LiveKit `devkey`, secret LiveKit par défaut (`devsecret...`) ou de moins de 32 caractères, `PUBLIC_BASE_URL` non HTTPS, `LIVEKIT_PUBLIC_URL` hors `wss://` (clôt F-011).
- `get_settings()` est mis en cache.

## Base de données

- `create_engine(url)` : moteur asynchrone. SQLite (`aiosqlite`) par défaut, Postgres avec `postgresql+asyncpg://...`. Le dossier du fichier SQLite est créé au besoin.
- Sur chaque connexion SQLite : `PRAGMA foreign_keys=ON`, `journal_mode=WAL`, `busy_timeout=5000`.
- `get_session()` : dépendance FastAPI ; `create_session_factory(engine)` pour les tests et le worker (`expire_on_commit=False`).

## Migrations Alembic

- `backend/alembic.ini` et `backend/alembic/` ; `env.py` asynchrone (`run_sync`), `target_metadata=Base.metadata`, `render_as_batch=True` pour SQLite.
- Les migrations s'exécutent avec les clés étrangères désactivées (le mode batch recrée les tables : sinon `ON DELETE CASCADE` supprimerait les lignes enfants), puis `PRAGMA foreign_key_check` vérifie la base. `run_migrations()` ne touche pas à la configuration des logs de l'application.
- Les migrations générées sont formatées par `ruff` (`post_write_hooks` dans `alembic.ini`, `ruff` doit être dans le PATH, par exemple via `uv run`).
- Un hook `render_item` dans `env.py` écrit `voicelab.core.models.UTCDateTime()` et ajoute l'import dans les migrations générées (clôt F-013).
- `make migrate` applique les migrations. Créer une migration : `uv --directory backend run alembic revision --autogenerate -m "..."`, puis `ruff format`.
- `run_migrations(url=None)` est synchrone (l'`env.py` démarre sa propre boucle) : depuis du code asynchrone, `await asyncio.to_thread(run_migrations)`. Seul `api` l'appelle ; l'image de l'API doit contenir `alembic.ini` et `alembic/` à côté de `src/`.
- Les tests vérifient `upgrade head`, `downgrade base` et `alembic check` (aucune différence avec les modèles).

## Données par défaut

`seed_defaults(session, settings)` est idempotent : il crée le profil `default` (français, 600 s, outils `end_call` et `get_current_time`) et les lignes `provider_config` `llm`, `stt`, `tts` (preset `cloud-start`, URL, modèle et voix à `NULL`). Il ne modifie jamais une ligne existante et ne stocke jamais de clé d'API. `providers.resolve.resolve_provider(kind, row, settings)` renvoie les valeurs effectives : la valeur de la base si elle n'est pas `NULL`, sinon celle de l'environnement.

## Sources

- pydantic-settings : https://pydantic.dev/docs/validation/latest/concepts/pydantic_settings/ (listes avec `NoDecode`, `env_file`, `extra`)
- SQLAlchemy 2.1 asyncio : https://docs.sqlalchemy.org/en/21/orm/extensions/asyncio.html (`create_async_engine`, `async_sessionmaker`, évènements sur `sync_engine`)
- Alembic, modèle asynchrone : https://alembic.sqlalchemy.org/en/latest/cookbook.html#using-asyncio-with-alembic
- Alembic, `render_item` et `alembic check` : https://alembic.sqlalchemy.org/en/latest/autogenerate.html
- Alembic, mode batch SQLite : https://alembic.sqlalchemy.org/en/latest/batch.html
- pytest : https://docs.pytest.org/en/stable/how-to/fixtures.html
- pytest-asyncio (fixtures asynchrones, mode auto) : https://pytest-asyncio.readthedocs.io/en/stable/concepts.html
