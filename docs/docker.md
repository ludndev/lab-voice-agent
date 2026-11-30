# Docker : images, compose et exploitation

Ticket T-037. Fichiers : `deploy/Dockerfile.api`, `deploy/Dockerfile.agent`, `deploy/docker-compose.yml`, `deploy/livekit.yaml`, `.dockerignore` (racine), `scripts/smoke_stack.sh`, `scripts/check_images.sh`.

## Démarrage

```bash
make env     # crée .env depuis .env.example (ne l'écrase jamais) ; renseigner les clés
make up      # construit les images manquantes, démarre livekit, agent, api et attend qu'ils soient « healthy »
make ps      # état et santé des services
make logs
make down    # arrête les conteneurs (le volume de la base est conservé)
make smoke   # démarre, vérifie, puis arrête (voir « Test de fumée »)
```

`make up`, `build`, `down`, `logs`, `ps` échouent avec un message clair si `.env` manque. La première construction de l'image de l'agent télécharge environ 460 Mo de poids de modèles (une fois ; ensuite couche en cache).

Équivalent sur l'hôte (sans Docker pour l'API et l'agent) : `make livekit-dev` (LiveKit seul dans Docker), puis `make dev` (API avec rechargement, agent en mode `dev`, `next dev`). Dans ce mode `LIVEKIT_URL` vaut `ws://localhost:7880` pour l'agent (variable du Makefile) ; dans Docker il est toujours `ws://livekit:7880`.

**Webhooks en mode hôte.** Avec `deploy/livekit.yaml`, LiveKit poste ses webhooks vers `http://api:8000`, nom qui n'existe pas quand l'API tourne sur l'hôte. `make livekit-dev` ajoute donc `deploy/docker-compose.host.yml`, qui monte `deploy/livekit.host.yaml` (identique sauf l'URL : `http://host.docker.internal:8000/webhooks/livekit`, un test le vérifie) et mappe `host.docker.internal` sur la passerelle de l'hôte (`host-gateway`). L'API doit écouter sur toutes les interfaces (c'est le défaut, `API_HOST=0.0.0.0`) et le pare-feu de l'hôte doit laisser passer le pont Docker. Contrôle : `docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.host.yml --env-file .env exec livekit wget -q -O - http://host.docker.internal:8000/healthz` (réponse `{"status":"ok"}` avec l'API lancée) ; les journaux de `livekit` montrent ensuite `sent webhook ... host.docker.internal` après la création d'une room. Vérifié.

## Disposition des images

Contexte de construction : la **racine du dépôt** (l'image de l'API a besoin de `admin/` et de `backend/`), d'où `deploy/Dockerfile.*` plutôt que `backend/Dockerfile`. Un seul `.dockerignore` à la racine : `.git`, **les fichiers `.env*` à toute profondeur** (`**/.env`, `**/.env.*` : `admin/.env.local` serait sinon lu par `next build`, qui recopie les variables `NEXT_PUBLIC_*` dans l'export servi), les clés (`**/*.pem`, `**/*.key`, `**/id_*`), `node_modules`, `.venv`, `admin/out`, bases de données, `backend/tests`, `docs`, `scripts` n'entrent jamais dans le contexte, donc jamais dans une image. `scripts/check_context.sh` le prouve : il plante des leurres (`admin/.env.local`, `backend/.env`, un `.pem`, un `.key`), construit un contexte jetable (`FROM scratch` + `COPY .`, export local) et échoue si un leurre, un `.env*`, une clé ou `.git` y figure (testé : sans les motifs, il échoue). `scripts/check_images.sh` vérifie en plus qu'aucun fichier `.env*` n'existe dans les images.

### `Dockerfile.api` (trois étapes)

1. `admin` : `node:22.23.5-bookworm-slim`, pnpm via corepack (version du champ `packageManager`, 12.21.0), `pnpm install --frozen-lockfile` (cache BuildKit du magasin pnpm), `pnpm build` : export statique `out/`.
2. `builder` : `python:3.12.16-slim-bookworm`, `uv` copié depuis l'image officielle `ghcr.io/astral-sh/uv:0.11.32`, `uv sync --frozen --no-install-project` (dépendances seules, couche en cache), puis le projet. Pas de groupe `dev` (`UV_NO_DEV=1`). Le projet est installé **en mode éditable** : `voicelab.core.migrations.BACKEND_DIR` et `static.py` calculent leurs chemins depuis l'emplacement de `src/`, donc `src/`, `alembic.ini` et `alembic/` sont tous trois copiés sous `/app`. Un échec est détecté tôt : `check_migration_files()` lève une erreur claire au démarrage si les fichiers manquent (tests `test_migration_files_sit_next_to_src` et `test_missing_migration_files_fail_with_a_clear_message`), et `scripts/check_images.sh` le vérifie dans l'image.
3. `runtime` : image slim, utilisateur non root `voicelab` (uid 10001), `/app` en lecture seule pour lui (propriété de root), l'export admin dans `/app/admin-out` (`ADMIN_DIST_DIR`), `DATABASE_URL` par défaut dans `/data` (volume), `PYTHONUNBUFFERED=1`, `HEALTHCHECK` Python sur `/healthz` (pas de `curl`), `ENTRYPOINT ["voicelab-api"]`. C'est le **seul** lanceur pris en charge : une commande `uvicorn` brute journalise les chaînes de requête (jetons). Aucun `.env`, aucun secret : tout vient de l'environnement. L'init (`tini`) est fourni par le runtime : `init: true` dans compose, `docker run --init` sinon.

### `Dockerfile.agent`

Mêmes étapes `builder` (couches identiques, réutilisées par le cache BuildKit), sans l'étape admin ni la base. Choix : l'image copie **tout** `backend/src` (le worker importe `voicelab.core`), pas seulement `agent/` et `core/` : `src` est minuscule face aux dépendances et un découpage fragile n'en vaut pas la peine. Elle garde `alembic/` par symétrie (aucune migration depuis le worker). Étape finale :

- `tzdata` : déjà présent dans l'image Python slim ; la construction échoue (`zoneinfo.ZoneInfo('Africa/Porto-Novo')`) s'il disparaissait, au lieu de retomber silencieusement sur UTC ;
- pas de `ffmpeg` ni de bibliothèque système : le décodage audio passe par PyAV (roues avec bibliothèques embarquées), `onnxruntime` embarque ses dépendances ; vérifié en exécutant un vrai worker dans l'image ;
- `voicelab-agent download-files` **à la construction**, sous l'utilisateur non root, dans `HF_HOME=/opt/models/huggingface` (461 Mo) ; ensuite `HF_HUB_OFFLINE=1` : aucun appel au hub de modèles à l'exécution. `LIVEKIT_AGENTS_PRELOAD_LOCAL_INFERENCE=0` comme le code le pose lui-même ;
- aucun `HTTPS_PROXY` / `HTTP_PROXY` (le worker les applique aussi à `LIVEKIT_URL`, erreur 405 observée) ;
- `HEALTHCHECK` sur le port 8081 du worker (`GET /` : 200 une fois enregistré auprès de LiveKit, 503 avant ou si la connexion est perdue depuis plus de 30 s ; vérifié dans `livekit/agents/worker.py` 1.9.0) ;
- `SIGTERM` : le worker cesse d'accepter des jobs et attend la fin des appels en cours (drain, 1 h au maximum par défaut du paquet).

Tailles mesurées (disque, une fois décompressées) : api **1,33 Go** (796 Mo de venv, 355 Mo compressée), agent **2,14 Go** (685 Mo compressée, dont 461 Mo de poids). Les deux venv sont identiques (`livekit-agents[openai,silero,turn-detector]` est une dépendance du projet entier : `voicelab.core` importe la fabrique de fournisseurs). Piste pour alléger l'API : séparer les dépendances de l'agent dans un groupe optionnel (hors périmètre, voir le ticket).

## Compose

| Service | Image | Port publié | Santé |
| --- | --- | --- | --- |
| `livekit` | `livekit/livekit-server:v1.13.11` (tag et condensat) | `127.0.0.1:7880` (signalisation), `7881/tcp`, `7882/udp` (média) | `wget` sur `/` |
| `agent` | `voicelab-agent:dev` | aucun (8081 interne) | `GET /` du worker |
| `api` | `voicelab-api:dev` | `127.0.0.1:8000` | `GET /healthz` |

Ordre de démarrage (`depends_on` avec `condition: service_healthy`) : `livekit`, puis `agent` (enregistré), puis `api`. L'API attend l'agent car un dispatch envoyé avant la ligne `registered worker` reçoit « no servers available » et est perdu. Revers : si l'agent ne devient jamais sain (poids manquants, mémoire, `LIVEKIT_URL` injoignable), `make up` échoue et **aucune API ne tourne** pour diagnostiquer : lire `docker compose -f deploy/docker-compose.yml --env-file .env logs agent` (et `ps` pour la santé). La vraie correction est la nouvelle tentative de dispatch bornée côté API (T-031), qui permettra de ne plus conditionner l'API à l'agent. Conséquence : l'agent démarre avant que l'API ait migré la base ; il ne l'ouvre pas encore (T-034 devra tolérer une base vide au démarrage, ou migrer dans une étape dédiée). Un redémarrage ultérieur de l'agent seul ne change rien pour l'API. Le délai de nouvelle tentative de dispatch côté API reste à écrire (T-031).

### Variables

Les conteneurs **ne lisent pas** `.env` : seules les variables listées dans le compose les atteignent (jamais `HTTPS_PROXY`). Variables spécifiques à Docker, lues par le compose seulement (section dédiée de `.env.example`) :

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `DOCKER_DATABASE_URL` | `sqlite+aiosqlite:////data/voicelab.db` | `DATABASE_URL` dans les conteneurs (le `./data/...` de `.env` est un chemin d'hôte). Postgres : `postgresql+asyncpg://...` |
| `API_PUBLISH_ADDR`, `API_PUBLISH_PORT` | `127.0.0.1`, `8000` | adresse et port d'hôte de l'API |

`TRUSTED_PROXY_IPS` n'est pas propre à Docker : c'est un réglage validé de l'application (voir [calls-api.md](calls-api.md)), que le compose transmet tel quel au conteneur `api`. Vide (défaut) : les en-têtes `X-Forwarded-*` sont ignorés. L'application est la seule autorité (`*` et les noms d'hôte sont refusés).

`LIVEKIT_URL` est forcé à `ws://livekit:7880` (adresse interne) ; `LIVEKIT_PUBLIC_URL` (navigateur) et `PUBLIC_BASE_URL` viennent de `.env`. Avec `APP_ENV=prod` l'API refuse les valeurs de développement (voir [backend-foundation.md](backend-foundation.md)).

### Webhooks LiveKit

`deploy/livekit.yaml` déclare `webhook.urls: [http://api:8000/webhooks/livekit]`. La clé de signature (`webhook.api_key`) est le **nom** de la clé, pas un secret : le compose la fournit par `LIVEKIT_WEBHOOK_API_KEY`, valant `LIVEKIT_API_KEY`, donc identique à la clé qui signe et que l'API vérifie. LiveKit envoie un `POST` signé (JWT dans `Authorization`, type `application/webhook+json`), réessaie quelques fois sans garantie de livraison.

Vérifié de bout en bout avec la route de T-031 (`scripts/smoke_call.py`, voir plus bas) : les événements d'une vraie room arrivent sur `http://api:8000/webhooks/livekit`, la signature est acceptée et l'appel passe à `active`.

### Volumes et base de données

`voicelab-data` (volume nommé local) est monté sur `/data` dans `api` **et** `agent` : l'agent n'ouvre pas la base avant T-034, qui persistera transcriptions et latences. SQLite en mode WAL ne tient que sur un **volume local d'un seul hôte** (jamais NFS ou partage réseau, ni certains bind mounts de Docker Desktop). Plusieurs hôtes, ou plusieurs répliques de l'API : Postgres (`DOCKER_DATABASE_URL=postgresql+asyncpg://...`). Seule l'API migre (`run_migrations` au démarrage). Sauvegarde : `docker run --rm -v voicelab_voicelab-data:/data -v "$PWD":/backup alpine tar czf /backup/data.tgz -C /data .` (arrêter l'API avant, ou utiliser `sqlite3 .backup`). Le volume est créé avec le propriétaire de l'image (uid 10001).

### Durcissement

- `read_only: true` + `tmpfs: /tmp` pour `api` et `agent`, `cap_drop: [ALL]`, `no-new-privileges`, utilisateur non root, `pids_limit`. **Testé** : la pile entière démarre et un job d'agent s'exécute dans ces conditions.
- `livekit` : `read_only: true` avec `tmpfs: /tmp` (testé : sain, webhooks et média inchangés), `cap_drop: [ALL]`, `no-new-privileges`, `pids_limit: 1024`, `mem_limit: 1g` (l'image tourne en root et ne demande aucune capacité : ports > 1024).
- Poids de modèles de l'agent : téléchargés en root, lisibles par l'utilisateur d'exécution mais **non modifiables** (`go-w`, vérifié).
- **Secrets en clair dans l'inspection.** `docker compose config`, `docker inspect` et `docker compose exec ... env` affichent `LIVEKIT_API_SECRET`, `ADMIN_API_KEY`, `LIVEKIT_KEYS` et les clés de fournisseurs en clair, car ils passent par des variables d'environnement. Ne pas coller leur sortie dans un ticket, restreindre l'accès au socket Docker. Alternative : secrets Docker/compose (`secrets:` monté dans `/run/secrets`), qui demanderait des variables `*_FILE` côté application (non prévues ici).
- Journaux `json-file` limités à 3 × 10 Mo. Le motif et la transcription ne sont pas journalisés (voir [agent-worker.md](agent-worker.md)).
- Réseau : un pont `voicelab` dédié ; seuls l'API (`127.0.0.1`) et les ports média LiveKit sont publiés. Rappel : Docker contourne `ufw` pour les ports publiés.
- Images : étiquettes de base épinglées par condensat (tag et `sha256`), pas de `latest`, pas de secret, pas de `.env`.

### Ressources et dimensionnement

Mesuré sur la pile au repos (2 processus de job préchauffés, un par CPU visible) : `api` 92 Mo, `agent` 1,03 Go (le processus d'inférence du détecteur de tour, environ 1 Go, plus un processus préchauffé par CPU), `livekit` 16 Mo. Règle (voir [agent-worker.md](agent-worker.md)) : **1 Go + environ 240 Mo par appel simultané** pour l'agent ; le compose fixe `mem_limit` à `3g` (agent, soit environ 8 appels) et `512m` (api). Si l'agent dépasse sa limite, le noyau tue le conteneur, donc **tous** les appels en cours. Ajuster avec `docker stats`.

CPU : `load_threshold` du worker est 0,7 (moyenne sur 5 s) : au-delà il refuse de nouveaux jobs et LiveKit répond « no servers available » à un dispatch. Un petit hôte (1 à 2 vCPU) supporte un appel à la fois (VAD, décodage MP3 du TTS, détecteur de tour). Prévoir environ 1 vCPU par appel simultané et le mesurer en T-036 ; ne pas passer le seuil au-dessus de 1 (refusé en production).

`stop_grace_period` : 11 min pour l'agent (appel de 600 s par défaut plus la marge ; un profil peut aller jusqu'à 3600 s : `docker compose down` attend alors jusqu'à la limite avant `SIGKILL`) ; 30 s pour l'API.

### Enquête : requête DNS vers 8.8.8.8

Observée une fois sur six appels, au démarrage d'un processus de job. Résultat : dans les paquets installés, la chaîne `8.8.8.8` figure dans la bibliothèque native `livekit/rtc/resources/liblivekit_ffi.so` (libwebrtc) et, en commentaire, dans un fichier `.proto` d'API Google sans effet ; aucun code Python des dépendances ne la contient. C'est le comportement connu de libwebrtc : pour choisir l'adresse locale sortante, il « connecte » un socket UDP vers `8.8.8.8:53` (sélection de route, aucun contenu utile). Ce n'est donc pas une requête applicative. Conséquences : elle n'est pas nécessaire (en son absence, libwebrtc retombe sur les interfaces locales), elle peut être bloquée par un pare-feu sortant sans effet, et elle ne dépend pas de l'image. Limite : confirmé par analyse du binaire et du code, pas par capture de paquets (le bac à sable de test n'a pas de sortie réseau pour les conteneurs).

## Reverse proxy et HTTPS (minimum, exemple complet en T-071)

Le navigateur exige HTTPS pour le microphone et `wss://` pour la signalisation (voir [runbook.md](runbook.md)). Pour un TLS devant l'API :

- Le proxy (Traefik) joint l'API sur son réseau (`api:8000`) ; ne plus publier le port (`API_PUBLISH_ADDR` à l'adresse d'un pont local, ou retirer `ports` avec un fichier de surcharge).
- Transmettre `X-Forwarded-For`, `X-Forwarded-Proto` et `Host` ; mettre `TRUSTED_PROXY_IPS` à l'adresse du proxy (sinon l'adresse cliente vue par l'API est celle du proxy et **tous** les clients partagent son budget de limitation). N'écrire que des **réseaux normalisés** (`172.20.0.0/16`, pas `172.20.0.1/16`) ou une IP fixe ; l'application normalise de toute façon la valeur avant de la donner à uvicorn (qui, lui, n'accorde jamais sa confiance à un CIDR avec des bits d'hôte), mais un réseau trop large fait confiance à tous ses conteneurs. Trouver le réseau du compose : `docker network inspect voicelab_voicelab --format '{{(index .IPAM.Config 0).Subnet}}'` (le proxy doit être rattaché à ce réseau, `networks: [voicelab_voicelab]` en `external`), ou fixer le sous-réseau dans le compose (bloc `ipam` commenté de `networks.voicelab`, plage libre sur l'hôte) et donner au proxy une IP fixe, qui est la valeur la plus précise.
- Ajouter un middleware de limitation de débit sur `/v1/calls/*/join`.
- LiveKit : `wss://livekit.<domaine>` doit atteindre `127.0.0.1:7880` (WebSocket, pas de mise en cache) ; `LIVEKIT_PUBLIC_URL` en `wss://`. Le **média n'est pas proxifié** : 7881/tcp et 7882/udp restent publiés, `LIVEKIT_NODE_IP` = IP publique, TURN/TLS selon le runbook.
- `PUBLIC_BASE_URL` en `https://...`, `APP_ENV=prod`.

## Mise à jour

Épingles (tag **et** condensat) : `python:3.12.16-slim-bookworm`, `node:22.23.5-bookworm-slim`, `ghcr.io/astral-sh/uv:0.11.32`, `livekit/livekit-server:v1.13.11`. Pour monter de version : vérifier l'existence du tag (API Docker Hub), relever le condensat (`docker buildx imagetools inspect <image:tag>`), modifier les trois `ARG` des Dockerfiles (et le compose pour LiveKit), reconstruire (`make build`) et lancer `make smoke`. Changer un `ARG` invalide le cache. Les dépendances Python/Node suivent `uv.lock` et `pnpm-lock.yaml` (`--frozen`) ; `admin/pnpm-workspace.yaml` (surcharges `overrides` du lockfile) est copié avec eux dans l'étape `admin`.

## Test de fumée et CI

- `make smoke` (`scripts/smoke_stack.sh`) : **isolé** d'une pile qui tourne. Projet compose `voicelab-smoke` (conteneurs, réseau et volume propres), fichier d'environnement fabriqué depuis `.env.example` (ni `.env` ni variables du shell), ports d'hôte libres tirés au hasard (`API_PUBLISH_PORT`, `LIVEKIT_HOST_PORT_*`). Il contrôle `/healthz`, `/readyz`, `/admin/`, `/join/`, LiveKit et la ligne `registered worker`, puis supprime **uniquement son projet** (volume compris), même sur erreur ou Ctrl-C (`trap`). Testé avec une pile `make up` en marche : elle reste intacte. Si `uv` est installé (`SMOKE_CALL=0` pour passer), il enchaîne `scripts/smoke_call.py` : appel `web` créé par l'API (Bearer admin), clé de join échangée (et refusée à la seconde utilisation, 410), vrai participant LiveKit `user-<id>` connecté avec le jeton, webhook signé reçu par l'API à travers le compose (`http://api:8000/webhooks/livekit`) : l'appel devient `active`, puis `hangup` : `completed` et room supprimée. Les fournisseurs LLM/STT/TTS sont des valeurs factices (aucun appel de modèle, l'agent ne parle pas). Exécution réelle vérifiée sur la pile temporaire ; dans la CI le job installe `uv` pour l'inclure (quelques secondes de plus).
- `make check-images` lance `scripts/check_context.sh` (exclusions du contexte) puis `scripts/check_images.sh` (conteneur nommé, supprimé avec son volume anonyme, `trap`) : utilisateur non root, `HEALTHCHECK`, export admin, `alembic.ini` et `alembic/` à côté de `src/`, aucun `.env`/`.git`/`tests` dans les images, démarrage de l'API avec un environnement minimal en `read_only`, migrations sur `/data`, poids de modèles présents dans l'agent, `tzdata`, aucune variable de proxy.
- Job `docker` de la CI (filtré par chemin, Makefile compris, alimente `ci-ok`) : `compose config`, hadolint **v2.15.1 épinglé par tag et condensat** (la v2.12 signalait DL3006 sur les `FROM ${ARG}` épinglés par condensat), `check_context.sh`, construction des deux images avec le cache BuildKit GitHub Actions (`type=gha`, une portée par image : les couches de dépendances et les 461 Mo de poids ne sont retéléchargés que si `uv.lock`, `pnpm-lock.yaml` ou le Dockerfile changent), `check_images.sh`, puis `smoke_stack.sh` avec `SMOKE_UP_FLAGS=--no-build`. Limites de débit de Docker Hub : les `FROM` sont paramétrables ; si les tirages anonymes renvoient 429, passer `PYTHON_IMAGE=mirror.gcr.io/library/python:3.12.16-slim-bookworm@sha256:<condensat>` et `NODE_IMAGE=mirror.gcr.io/library/node:...` en `build-args` (le miroir sert les mêmes condensats : vérifié pour Python). Aucun identifiant n'est stocké dans le dépôt ; une connexion Docker Hub en lecture seule demanderait un secret de dépôt fourni par le propriétaire.

## Dépannage

| Symptôme | Cause et remède |
| --- | --- |
| `.env is missing` | `make env`, puis renseigner les clés. |
| `no servers available` à la création d'un appel | Le worker n'est pas enregistré (démarrage, perte de connexion) ou refuse le job (CPU > 70 %). `docker compose ps` (santé de `agent`), journaux `agent`, ligne `registered worker`. |
| Conteneur `agent` redémarre en boucle, code 137 | Mémoire insuffisante (`mem_limit`) : voir dimensionnement. |
| Pas de son ou connexion média impossible depuis un autre poste | `LIVEKIT_NODE_IP` n'est pas l'IP joignable ; 7881/tcp et 7882/udp ne sont pas ouverts. |
| `database is locked`, base corrompue | SQLite sur un volume réseau ; utiliser un volume local ou Postgres. |
| L'API refuse de démarrer en `prod` | Clés de développement ou URL non HTTPS (message nommant la variable). |
| `migration files not found` | `alembic.ini` ou `alembic/` absents à côté de `src/` (image construite hors de `deploy/Dockerfile.api`). |
| Premier démarrage lent de l'agent | Chargement des processus préchauffés et du détecteur de tour (jusqu'à environ 40 s) : `start_period` du healthcheck. |

## Sources

- Constructions multi-étapes et cache BuildKit : https://docs.docker.com/build/building/multi-stage/ et https://docs.docker.com/build/cache/optimize/
- uv dans Docker : https://docs.astral.sh/uv/guides/integration/docker/
- pnpm et corepack : https://pnpm.io/installation#using-corepack et https://nodejs.org/api/corepack.html
- Export statique Next.js : https://nextjs.org/docs/app/guides/static-exports
- Images Python slim : https://hub.docker.com/_/python (tag `3.12.16-slim-bookworm` vérifié via l'API Docker Hub)
- Compose, `healthcheck`, `depends_on` et `condition: service_healthy` : https://docs.docker.com/compose/how-tos/startup-order/ et https://docs.docker.com/reference/compose-file/services/
- `.dockerignore` : https://docs.docker.com/build/concepts/context/#dockerignore-files
- Webhooks LiveKit auto-hébergés (`webhook: api_key, urls`) : https://docs.livekit.io/home/server/webhooks/ ; variable `LIVEKIT_WEBHOOK_API_KEY` : `livekit-server help-verbose` (v1.13.11)
- Déploiement des agents (page de présentation) : https://docs.livekit.io/agents/ops/deployment/ ; santé du worker (`GET /`, 8081), drain sur SIGTERM, `load_threshold`, `num_idle_processes` : source de `livekit-agents` 1.9.0 (`worker.py`, `cli/cli.py`) et [agent-worker.md](agent-worker.md)
- Durcissement des conteneurs : https://docs.docker.com/engine/security/ et https://docs.docker.com/reference/compose-file/services/#read_only
- Ports publiés et pare-feu : https://docs.docker.com/engine/network/packet-filtering-firewalls/
