# Architecture

Source de vérité fonctionnelle : [docs/spec/build-brief.md](spec/build-brief.md). Ce document fixe les décisions techniques que les tickets suivants doivent respecter.

## Vue d'ensemble

Trois services Docker : `api` (FastAPI, sert aussi l'admin statique et la page `/join`), `agent` (worker LiveKit Agents) et `livekit` (serveur WebRTC). Les modèles LLM, STT et TTS sont des endpoints externes compatibles OpenAI, interchangeables par configuration.

Un seul package Python, `voicelab`, avec quatre sous-paquets :

| Sous-paquet | Rôle | Règle d'import |
| --- | --- | --- |
| `voicelab.core` | configuration, modèles SQLAlchemy, services (appels, providers) | n'importe aucun canal de chat |
| `voicelab.api` | routes FastAPI, schémas, authentification | utilise `core` et l'interface `Channel`, jamais Slack directement |
| `voicelab.agent` | worker LiveKit Agents | utilise `core` ; jamais Slack |
| `voicelab.channels` | adaptateurs de canaux (`slack/` en V1) | implémente `channels.base.Channel` |

L'interface `Channel` et le port `CallsPort` sont définis dans `voicelab/channels/base.py`. Ajouter un canal revient à écrire un nouvel adaptateur. L'adaptateur Slack (T-040, [slack-adapter.md](slack-adapter.md)) est le seul module qui importe `slack_sdk` et `slack_bolt` (un test le vérifie) ; le lifespan de l'API le construit quand `SLACK_BOT_TOKEN` et `SLACK_APP_TOKEN` sont définis, le démarre en tâche de fond (une panne Slack n'empêche jamais l'API de démarrer) et l'arrête à l'extinction.

## Cycle de vie d'un appel

1. `/callme` ou `POST /v1/calls` : le service d'appels crée un `Call` (`ringing`), une room LiveKit `call-<id>`, dispatche explicitement l'agent `voice-agent` et génère une clé de join à usage unique (5 minutes, seul le hash est stocké).
2. Le canal enregistre l'appel (`Channel.register_call`, Slack : `calls.add`) puis poste la carte (`Channel.post_call_card`).
3. L'utilisateur clique : la page `/join` échange la clé contre un token LiveKit (`POST /v1/calls/{id}/join`) et rejoint la room.
4. L'agent (worker `voice-agent`, voir [agent-worker.md](agent-worker.md)) accueille et dialogue ; la persistance de chaque tour en base est le ticket T-034 (`SessionObserver`) : le worker de T-033 n'écrit rien en base.
5. Les webhooks LiveKit font évoluer le statut et synchronisent les participants avec le canal.
6. Fin d'appel : `Channel.end_call` avec la durée.

### Machine à états

| De | Vers | Déclencheur |
| --- | --- | --- |
| `ringing` | `active` | `participant_joined` de l'utilisateur |
| `ringing` | `missed` | aucun join sous 60 s, ou raccrochage avant l'arrivée (événement `cancelled`) |
| `ringing` | `rejected` | `call_rejected` du canal |
| `ringing` | `failed` | erreur définitive (canal, LiveKit) |
| `active` | `completed` | départ de l'utilisateur, outil `end_call`, durée maximale, raccrochage |
| `active` | `failed` | erreur définitive |

Les statuts `completed`, `missed`, `rejected` et `failed` sont terminaux (`TERMINAL_STATUSES`). Toute transition hors de ce tableau est refusée. Passer à `missed`, `rejected` ou `failed` ferme la room et termine l'appel côté canal : aucune room orpheline. Ces effets de bord sont portés par `CallLifecycle` (`core/services/lifecycle.py`, voir [livekit-integration.md](livekit-integration.md)).

## Décision : comment l'agent obtient sa configuration et écrit les transcriptions

Choix retenu (option a) :

- L'API résout la configuration au moment de l'appel (profil de l'agent, `provider_config` fusionné avec l'environnement, **sans les clés**) et la place dans les métadonnées du dispatch. L'agent y lit tout ce dont il a besoin ; les clés d'API viennent de son propre environnement.
- L'agent écrit `transcript_turn` et `call_event` directement dans la base partagée.
- SQLite en développement : un volume partagé entre `api` et `agent`, avec `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON` (obligatoire : sans cela `ON DELETE CASCADE` ne s'applique pas) et `busy_timeout`. Postgres via `DATABASE_URL` pour un usage durable.

Limites à connaître (WAL sur un volume partagé) :

- Le mode WAL repose sur un fichier de mémoire partagée (`-shm`) et sur le verrouillage de fichiers : il n'est sûr que sur un **volume Docker nommé local, sur un seul hôte**. Il ne l'est pas sur NFS ou un autre système de fichiers réseau, ni sur certains bind mounts (Docker Desktop).
- SQLite n'autorise qu'un seul écrivain à la fois : des erreurs `SQLITE_BUSY` sont possibles quand `api` et `agent` écrivent en même temps ; `busy_timeout` les atténue.
- Pour plusieurs hôtes ou un usage durable : Postgres (`DATABASE_URL`).
- Seul `api` exécute les migrations Alembic au démarrage ; l'agent n'appelle jamais `create_all` et attend que le schéma existe.

Option b (écrire via un endpoint interne authentifié de l'API) change le périmètre et nécessite l'accord de l'utilisateur ; elle n'est retenue que si le partage de la base échoue en pratique.

## Registre des canaux

Le cœur retrouve un adaptateur par son nom (`Call.channel`, par exemple `slack`) dans un registre `dict[str, Channel]` construit au démarrage de l'API (fichier `voicelab/core/channels.py`, créé par T-030 ; voir [calls-service.md](calls-service.md)) ; le canal `web` de développement et de test y est enregistré uniquement hors production. `Channel.register_call` renvoie `None` quand la plateforme ne peut pas créer l'appel seule (question 4 de la phase 0) : on poste alors un bouton vers `/join` via `post_call_card(channel_call_id=None, fallback_url=...)`.

## Dates et colonnes JSON

- Toutes les dates sont stockées et relues en UTC avec fuseau (`UTCDateTime`) : SQLite perd le fuseau à la lecture, ce qui ferait échouer les comparaisons avec `utcnow()` (expiration des clés de join, balayage `missed`). Une date sans fuseau est refusée à l'écriture.
- Les colonnes JSON sont suivies pour les modifications en place (`MutableList`, `MutableDict`).
- `updated_at` est rafraîchi à chaque mise à jour.

## Enregistrement des routes

Les routeurs sont déclarés dans un seul fichier, `voicelab/api/registry.py` (liste `ROUTERS`, créée par T-021 en même temps que `main.py` ; voir [api-foundation.md](api-foundation.md)), que `main.py` parcourt. Les tickets ajoutent une ligne à ce registre et ne modifient pas `main.py`, ce qui évite les conflits entre PR parallèles. Le montage `StaticFiles` de l'admin (`voicelab/api/static.py`, [admin-scaffold.md](admin-scaffold.md)) reste toujours le dernier.

Les routes d'appels (T-031 : `calls.py`, `join.py` publique, `webhooks.py` publique) sont décrites dans [calls-api.md](calls-api.md). Le câblage de T-039 est terminé : le lifespan instancie `CallService` avec `rooms` et `lifecycle`, la création d'appel arme le minuteur `missed`, et le webhook LiveKit fait passer l'appel à `active` puis `completed`.

## Fichiers générés

`openapi.json`, `admin/src/api/schema.d.ts` et `backend/uv.lock` ne se fusionnent jamais à la main : après un rebase on les régénère (`make regen` : `openapi.json` puis le client TypeScript `pnpm gen:api`).

## Processus et canaux

- Socket Mode Slack : un seul worker et une seule connexion (pas de `--reload` ni de workers multiples côté API pour la production).
- Les minuteurs en mémoire (60 s avant `missed`) sont perdus au redémarrage : au démarrage, un balayage (`sweep_stale_calls`, lancé par le lifespan de l'API, sûr avec plusieurs workers grâce au compare-and-set) met à jour les appels `ringing` ou `active` périmés et réarme les minuteurs des appels `ringing` encore récents. Le dispatch de l'agent n'embarque jamais les clés d'API (voir [livekit-integration.md](livekit-integration.md)).
- Aucune clé, aucun token ni texte de transcription dans les logs.

## Sources consultées

- SQLite WAL : https://www.sqlite.org/wal.html
- SQLite clés étrangères : https://www.sqlite.org/foreignkeys.html
- SQLAlchemy `TypeDecorator` et types mutables : https://docs.sqlalchemy.org/en/20/core/custom_types.html et https://docs.sqlalchemy.org/en/20/orm/extensions/mutable.html
- Slack Calls API (`calls.add`, `calls.end`, participants) : https://docs.slack.dev/apis/web-api/ (relue en détail au ticket T-010)
- LiveKit Agents (dispatch explicite et métadonnées) : https://docs.livekit.io/agents/ (lue pour T-039, URL détaillées dans [livekit-integration.md](livekit-integration.md) ; worker relu pour T-033 : [agent-worker.md](agent-worker.md))

Quand `Call.channel_call_id` est `None` (mode bouton de secours), le cœur n'appelle ni `add_participant`, ni `remove_participant`, ni `end_call` sur le canal.
