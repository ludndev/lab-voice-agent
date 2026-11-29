# Prompt de build : lab agent voix appelable depuis Slack


## 1. Mission et périmètre

Tu es l'agent de build d'un lab (proof of concept) : un agent vocal IA que l'utilisateur déclenche et rejoint directement depuis Slack. Backend Python (FastAPI), audio temps réel via LiveKit, administration par une app Next.js exportée en statique.

**Objectif du lab.** Prouver de bout en bout qu'un bot Slack crée un appel dans Slack, que l'utilisateur le rejoint en un clic et qu'il converse avec un agent IA en français, avec une latence naturelle.

**Utilisateur.** Développeur backend freelance à Cotonou (Bénin), à l'aise avec Docker, Traefik et Hetzner. Il communique en français. Documentation et messages à l'utilisateur en français ; code, identifiants, commentaires et commits en anglais.

**À livrer (V1)**

- Commande Slack `/callme [motif]` : carte d'appel dans Slack, clic, conversation vocale avec l'agent.
- Appel initié par l'agent : `POST /v1/calls` vers un utilisateur Slack, avec un motif que l'agent annonce.
- LLM via OpenRouter au démarrage ; bascule 100 % locale (Ollama, faster-whisper, Kokoro ou Piper) par configuration, sans changer le code.
- API REST documentée : OpenAPI JSON + Scalar.
- Admin web Next.js statique : état des services, configuration de l'agent et des providers, historique et transcriptions, bouton « appeler maintenant ».

**Hors périmètre.** Appels téléphoniques (PSTN), autres canaux (Google Chat, Teams : seule l'interface est prévue), huddles Slack natifs (aucune API), multi-tenant, facturation, vidéo, app mobile native, distribution publique de l'app Slack.

**Décisions déjà prises (ne pas les rouvrir).** Slack comme premier canal, via la Calls API, derrière une interface de canal pour pouvoir en tester d'autres ; LiveKit pour l'audio ; FastAPI ; Next.js en export statique ; OpenRouter pour le LLM au départ.

## 2. Faits établis et points à vérifier d'abord

Slack n'établit pas l'appel : ton app enregistre un appel tiers et fournit une `join_url`, l'audio passe par LiveKit. Ce qui suit vient de la documentation Slack (Calls API) consultée le 2026-11-29 ; relis-la avant de coder.

**Établi**

- L'app enregistre l'appel avec `calls.add`, le met à jour avec `calls.update` (`title`, `join_url`, `desktop_app_join_url`), gère les participants avec `calls.participants.add` / `calls.participants.remove` et le termine avec `calls.end`.
- Scopes : `calls:read` et `calls:write`. Événements : `call_rejected` (un invité refuse) et `link_shared`.
- Flux avec slash command : l'app appelle `calls.add`, puis poste un bloc `call` (`call_id`) avec `chat.postMessage`. Si elle ne peut pas poster (canaux privés, DM multi-personnes, DM), elle répond à la slash command avec `response_type: in_channel` et le même bloc.
- Le paramètre `users` accepte des objets avec `slack_id`, `external_id`, ou les deux.
- Une app non partenaire ne peut démarrer un appel que par slash command (pas par l'icône d'appel).
- Aucune API pour piloter les huddles n'a été trouvée : ne pas en dépendre.
- Le micro du navigateur exige un contexte sécurisé : la page `/join` doit être servie en HTTPS (localhost mis à part).

**À vérifier en Phase 0 (go/no-go)**

| # | Question | Si non |
| --- | --- | --- |
| 1 | La carte d'appel s'affiche-t-elle avec un bouton pour rejoindre, dans un canal et dans un DM ? | Stop et rapport à l'utilisateur |
| 2 | Le clic ouvre-t-il bien la `join_url` dans le navigateur ? | Stop et rapport |
| 3 | L'invité (`users=[slack_id]`) reçoit-il une notification mobile, ou seulement la carte ? | Documenter ; la V1 continue |
| 4 | L'app peut-elle créer l'appel seule (DM, sans que l'utilisateur ait tapé `/callme`) ? | Appel sortant remplacé par un message avec bouton vers la page `/join` |
| 5 | `call_rejected` arrive-t-il en Socket Mode ? | Statut `rejected` non géré ; documenter |
| 6 | Un workspace gratuit ou sandbox suffit-il ? | Demander à l'utilisateur quel workspace utiliser |

Les questions 1 et 2 conditionnent tout le lab ; les questions 3 à 6 ajustent le périmètre.

## 3. Architecture

Trois services Docker tiennent le lab : `api` (FastAPI, sert aussi l'admin statique), `agent` (worker LiveKit Agents) et `livekit` (serveur WebRTC auto-hébergé). Les modèles (LLM, STT, TTS) sont des endpoints externes, interchangeables par configuration.

```
Utilisateur ── Slack ──(slash command, événements, Socket Mode)──► api (FastAPI)
    │                                                              │  ▲
    │ clic « rejoindre » → https://<host>/join/                     │  │ webhooks LiveKit
    ▼                                                              ▼  │
Page /join (Next.js statique) ──WebRTC──► livekit ◄──WebRTC── agent (LiveKit Agents)
                                                                     │
                                           VAD → STT → LLM → TTS ◄────┘
                                                 │     │     │
                          endpoints OpenAI-compatibles : OpenRouter, Ollama,
                          faster-whisper (Speaches), Kokoro, Piper, cloud STT/TTS

api ◄──► base de données (SQLite par défaut, Postgres via DATABASE_URL)
api ──► livekit : création de room, tokens, dispatch explicite de l'agent
api sert aussi l'admin statique (/admin) et la page publique /join
```

**Déroulement d'un appel**

1. `/callme` (ou `POST /v1/calls`) : l'API crée un `Call` au statut `ringing`, une room LiveKit `call-<id>`, dispatche l'agent et génère une clé de join à usage unique.
2. L'API appelle `calls.add` (`external_unique_id=<call_id>`, `join_url=https://<host>/join/?id=<call_id>&k=<clé>`, `title`, `users`), puis poste le bloc `call` dans Slack.
3. L'utilisateur clique. La page `/join` échange la clé contre un token LiveKit (`POST /v1/calls/{id}/join`, usage unique, validité 5 minutes), demande le micro et rejoint la room.
4. L'agent accueille en français et dialogue. Chaque tour est écrit en base (`transcript_turn`).
5. Les webhooks LiveKit `participant_joined` / `participant_left` mettent à jour le statut et déclenchent `calls.participants.add` / `calls.participants.remove`.
6. Fin d'appel (l'utilisateur quitte, l'outil `end_call`, ou la durée max) : `calls.end` avec la durée, statut `completed`.
7. Sans arrivée de l'utilisateur sous 60 secondes : `missed`. Sur `call_rejected` : `rejected`.

## 4. Stack technique

La stack est imposée ; seules les versions sont à confirmer au moment du build.

| Domaine | Choix | Notes |
| --- | --- | --- |
| Python | 3.12, `uv`, `ruff`, `pyright`, `pytest` | Dépendances verrouillées (`uv.lock`) |
| API | FastAPI, Pydantic v2, `pydantic-settings`, uvicorn | Un seul package Python `voicelab` avec trois entrées : `api`, `agent`, `core` |
| OpenAPI | `/openapi.json` exposé | `docs_url=None` et `redoc_url=None` : Swagger UI et ReDoc désactivés |
| Docs d'API | Scalar via `scalar-fastapi` | Route `/scalar` avec `get_scalar_api_reference(openapi_url=app.openapi_url, title=app.title)`, `include_in_schema=False` |
| Base de données | SQLAlchemy 2 async, Alembic | SQLite (aiosqlite) par défaut, Postgres via `DATABASE_URL` |
| Slack | `slack-bolt` async + `slack_sdk` | Socket Mode en dev ; mode HTTP prêt derrière une option de config |
| Audio temps réel | Serveur LiveKit auto-hébergé, `livekit-agents` (extras `openai`, `silero`, détecteur de tours si dispo), `livekit-api` | LiveKit Cloud possible via variables d'environnement, pas par défaut |
| Modèles | Endpoints compatibles OpenAI pour LLM, STT et TTS | OpenRouter au départ, local ensuite (voir section 6) |
| Admin | Next.js App Router, TypeScript strict, Tailwind CSS, `output: 'export'` | Client généré avec `openapi-typescript` + `openapi-fetch` ; `livekit-client` pour `/join` |
| Conteneurs | Docker Compose | Labels Traefik fournis en exemple, non obligatoires |

**Règle.** Vérifie les versions courantes sur PyPI, npm et dans la doc LiveKit au moment du build. L'API de LiveKit Agents a changé entre versions : n'écris aucun extrait de mémoire, lis la documentation actuelle.

## 5. Backend FastAPI

L'API est le contrat du lab : tout ce que fait l'admin passe par elle, rien n'est caché dans le frontend.

**Exposition**

- `GET /openapi.json` : schéma OpenAPI. `make openapi` exporte aussi `openapi.json` à la racine du repo, et la CI vérifie qu'il est à jour.
- `GET /scalar` : documentation Scalar (`include_in_schema=False`).
- `GET /healthz` (process vivant) et `GET /readyz` (base de données et LiveKit joignables).

**Authentification.** `Authorization: Bearer <ADMIN_API_KEY>` sur `/v1/*`, déclaré dans `securitySchemes` pour que Scalar permette de s'authentifier. Deux exceptions : `POST /v1/calls/{id}/join` (clé de join à usage unique) et `POST /webhooks/livekit` (signature vérifiée).

**Endpoints V1**

| Méthode | Chemin | Rôle |
| --- | --- | --- |
| GET | `/v1/status` | État de l'API, de LiveKit, de la connexion Slack et dernier test de chaque provider |
| GET, PUT | `/v1/agent` | Profil de l'agent : nom, langue, prompt système, message d'accueil, durée max, outils actifs |
| GET, PUT | `/v1/providers/{kind}` | `kind` vaut `llm`, `stt` ou `tts` : preset, `base_url`, modèle, voix. La clé d'API reste en variable d'environnement |
| POST | `/v1/providers/{kind}/test` | Test réel (LLM : mini complétion ; STT : transcription d'un échantillon ; TTS : synthèse courte), latence en ms |
| POST | `/v1/calls` | Crée un appel sortant `{channel, user_id, reason?}` ; renvoie l'appel et sa `join_url` |
| GET | `/v1/calls` | Liste paginée, filtrable par statut |
| GET | `/v1/calls/{id}` | Détail : événements, transcription, métriques de latence |
| POST | `/v1/calls/{id}/hangup` | Raccroche : ferme la room et appelle `calls.end` |
| POST | `/v1/calls/{id}/join` | Public : échange la clé de join contre `{livekit_url, token}` |
| DELETE | `/v1/calls/{id}/transcript` | Supprime la transcription |
| GET | `/v1/channels/{channel}/users` | Recherche d'utilisateurs Slack, pour le bouton « appeler » de l'admin |
| POST | `/webhooks/livekit` | Webhooks LiveKit |

En Socket Mode, Slack n'a pas d'endpoint HTTP. Si le mode HTTP est activé, ajoute `POST /slack/events`.

**Modèle de données** (identifiants ULID, dates en UTC ISO 8601)

- `agent_profile` : une seule ligne.
- `provider_config` : une ligne par `kind`.
- `call` : `id`, `status` (ringing, active, completed, missed, rejected, failed), channel (slack en V1), `channel_user_id`, `channel_conversation_id`, `channel_call_id`, `room_name`, `reason`, `created_at`, `started_at`, `ended_at`, `duration_s`.
- `call_event` : `call_id`, `type`, `payload` JSON, `at`.
- `transcript_turn` : `call_id`, `role` (user ou agent), `text`, `at_ms`.
- `join_key` : `call_id`, `key_hash`, `expires_at`, `used_at`. Seul le hash est stocké.

**Conventions**

- Erreurs en `application/problem+json` (RFC 9457) avec un `code` stable.
- Chaque route a un `operation_id` stable en camelCase, un `summary`, des `tags` et des exemples de modèles : le client TypeScript généré en dépend.
- CORS limité à `CORS_ORIGINS`.
- Logs JSON (structlog) corrélés par `call_id`. Jamais de token, de clé ni de texte de transcription dans les logs.
- La configuration des providers est relue à chaque nouvel appel : changer de modèle ne demande aucun redémarrage.

## 6. Agent vocal et providers de modèles

L'agent est un pipeline chaîné VAD, STT, LLM, TTS piloté par `AgentSession` (LiveKit Agents), avec des providers interchangeables par configuration.

**Comportement**

- Worker nommé `voice-agent`, dispatché explicitement par l'API à la création de l'appel avec des métadonnées (`call_id`, `reason`, profil). Pas de dispatch automatique.
- Dès que l'utilisateur rejoint, l'agent l'accueille en français. S'il y a un motif : « Bonjour, j'appelle pour : … ».
- Réponses courtes et parlables : pas de markdown, pas d'émojis, pas de listes. L'utilisateur peut couper la parole à l'agent.
- Outils V1 : `end_call` et `get_current_time` (ce dernier valide l'appel d'outils). Ajouter un outil doit rester trivial.
- Langue par défaut `fr`, `en` supporté. Le prompt système est éditable depuis l'admin et relu à chaque appel.
- Fin de session : 10 secondes après le départ du dernier humain, ou à `max_duration` (10 minutes par défaut) après avoir prévenu l'utilisateur.
- Chaque tour est enregistré dans `transcript_turn` et les latences par tour dans `call_event`. Cherche dans la doc LiveKit quels événements de session donnent les tours de parole et les métriques.

**Providers.** Une couche mince `voicelab/core/providers` construit les objets LiveKit à partir de `provider_config` et de l'environnement. Tous parlent le protocole compatible OpenAI, ce qui permet de basculer sans toucher au code.

| Profil | LLM | STT | TTS |
| --- | --- | --- | --- |
| `cloud-start` (V1) | OpenRouter (`https://openrouter.ai/api/v1`), modèle rapide avec appel d'outils, configurable | Endpoint compatible OpenAI (cloud) | Endpoint compatible OpenAI (cloud) |
| `local` | Ollama (`http://<hôte>:11434/v1`) | faster-whisper derrière un serveur compatible OpenAI (par exemple Speaches), langue `fr` | Kokoro-FastAPI ou Piper (voix française), compatible OpenAI |
| `mixed` | Au choix | Au choix | Au choix, par exemple LLM OpenRouter avec STT et TTS locaux |

- OpenRouter est une passerelle de LLM. Ne suppose pas qu'elle fournit STT et TTS : vérifie ce qu'elle propose réellement. Sinon, STT et TTS de la V1 passent par un endpoint compatible OpenAI (cloud), ou par le profil local si le matériel le permet.
- Modèles locaux : un LLM quantifié avec appel d'outils, un STT multilingue (Whisper ou équivalent) et un TTS avec voix française. Vérifie le support du français de Kokoro, ou prends Piper (voix `fr_FR`). Demande à l'utilisateur son matériel (GPU, CPU, RAM) avant de choisir les tailles de modèles.
- Aucune clé en base : les clés restent dans l'environnement, l'admin affiche seulement « clé présente » ou « clé absente ».

**Objectifs de latence (indicatifs, à mesurer).** Fin de parole jusqu'au premier son de l'agent : 1,5 s au plus en `cloud-start`, 3 s au plus en `local`. Le script `scripts/bench_latency.py` mesure le premier token du LLM, le temps de transcription et le premier octet audio du TTS, puis produit un tableau comparatif. N'optimise rien avant d'avoir mesuré.

## 7. Canal Slack (V1)

L'app Slack est créée depuis un manifest versionné et tourne en Socket Mode : aucune URL publique n'est nécessaire pour les commandes et les événements.

**Interface de canal.** Tout le code Slack vit dans `voicelab/channels/slack/` derrière une interface `Channel` : créer et terminer un appel, poster la carte d'appel, recevoir les événements, lister les utilisateurs. L'API, l'agent et la base n'importent jamais Slack directement ; ajouter un autre canal revient à écrire un nouvel adaptateur.

**Installation**

- backend/src/voicelab/channels/`slack/manifest.yaml` (commité) : utilisateur bot, Socket Mode activé, slash command `/callme` (description : « Appeler l'agent vocal »), abonnement à l'événement `call_rejected`. N'ajoute `link_shared` que si la Phase 0 montre qu'il est nécessaire.
- Scopes bot : `calls:read`, `calls:write`, `commands`, `chat:write`, `im:write`, `users:read`. Confirme la liste exacte avec la doc et ne demande que le nécessaire.
- Variables : `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` (portée `connections:write`) et `SLACK_SIGNING_SECRET`.
- L'utilisateur crée l'app dans son workspace à partir du manifest. Documente les étapes dans le README en français.

**`/callme [motif]`**

1. Réponse immédiate (moins de 3 secondes) pour accuser réception.
2. Création de l'appel : room, dispatch de l'agent, clé de join.
3. `calls.add` avec `external_unique_id=<call_id>`, `join_url`, `title` et `users=[{slack_id: <demandeur>}]`.
4. `chat.postMessage` avec un bloc `call` (`call_id`). Si c'est impossible (canal privé, DM), réponse à la commande en `in_channel` avec le même bloc.
5. Enregistrement de `channel_call_id` sur l'appel.

**Appel sortant (`POST /v1/calls`).** Même séquence, mais l'API ouvre le DM avec `conversations.open` et y poste la carte. Le fait de créer l'appel sans commande préalable est la question 4 de la Phase 0. Si elle échoue, envoie à la place un message Block Kit avec un bouton qui ouvre la page `/join`.

**Événements et synchronisation**

- `call_rejected` : statut `rejected` et message de courtoisie.
- Webhooks LiveKit : `calls.participants.add` à l'arrivée, `calls.participants.remove` au départ, `calls.end` avec la durée à la fin.
- Appel non rejoint sous 60 secondes : statut `missed` et `calls.end`.

**Sécurité et robustesse**

- Allowlist `SLACK_ALLOWED_USER_IDS` (par défaut, seul l'installateur de l'app). Toute autre personne reçoit un refus poli.
- Les erreurs Slack passent par le mécanisme de retry du SDK (limites de débit). Un échec définitif met l'appel en `failed` avec un événement explicite.
- Tests : fixtures de payloads Slack et `WebClient` simulé. Aucun test ne contacte le vrai Slack en CI.

## 8. Interface d'administration (Next.js, export statique)

L'admin est une app Next.js minimaliste, 100 % côté client, compilée en fichiers statiques que l'API sert sans Node.

**Contraintes d'export**

- App Router, TypeScript strict, `output: 'export'`, `images: { unoptimized: true }`, `trailingSlash: true`. Pas de `basePath` : les pages vivent sous `/admin/` et `/join/`.
- Interdits : routes API, Server Actions, middleware, `next/image` optimisé, cookies côté serveur, routes dynamiques sans `generateStaticParams`. Utilise des paramètres de requête, par exemple `/admin/calls/detail/?id=…`.
- `pnpm build` produit `out/`. Le Dockerfile de l'API copie `out/` ; FastAPI le sert avec `StaticFiles(html=True)` monté en dernier sur `/`, après toutes les routes d'API. Le même dossier peut aussi être posé sur un hébergement statique (configurer alors CORS).
- Configuration sans rebuild : `public/config.json` (`{ "apiBaseUrl": "…" }`) chargé au démarrage. Aucun secret dans le bundle.

**Authentification.** Un écran « clé d'admin ». La clé reste en mémoire et dans `sessionStorage` (jamais `localStorage`), et part en `Bearer`. La déconnexion l'efface.

**Client d'API.** `openapi-typescript` génère `src/api/schema.d.ts` depuis `openapi.json`, `openapi-fetch` fait les appels. `pnpm gen:api` régénère ; la CI échoue en cas de diff.

**Design.** Minimaliste : Tailwind, une colonne de navigation, police système, thème clair ou sombre automatique, pas de bibliothèque UI lourde (des composants shadcn copiés sont acceptables), pas d'animation inutile, formulaires accessibles (labels, focus visible). Interface en français. Aucun tracking.

**Pages**

| Route | Contenu |
| --- | --- |
| `/admin/` | Tableau de bord : statut API, LiveKit, Slack, LLM, STT, TTS (avec latence du dernier test), 5 derniers appels, bouton « Appeler maintenant » (canal, utilisateur + motif) |
| `/admin/calls/` | Liste des appels, filtre par statut |
| `/admin/calls/detail/?id=` | Chronologie des événements, transcription, durée, latences par tour, suppression de la transcription |
| `/admin/agent/` | Nom, langue, prompt système, message d'accueil, durée max, outils |
| `/admin/providers/` | LLM, STT, TTS : preset, `base_url`, modèle, voix, présence de la clé, bouton Tester |
| `/admin/channels/` | État de la connexion de chaque canal, allowlist, rappel des étapes d'installation |
| `/admin/settings/` | URL publique, rétention des transcriptions, version |
| `/join/?id=&k=` | Page publique (la clé de join n'est consommée qu'au clic sur « Rejoindre », jamais au chargement de la page) : bouton « Rejoindre », demande du micro, jauge de niveau, mute, raccrocher, sous-titres en direct si disponibles (via `livekit-client`) |

## 9. Repo, configuration et déploiement

Le repo s'appelle `lab-voice-agent` : un seul dépôt, un package Python, une app Next.js. Le nom reste générique : Slack n'est que le premier canal de chat, et les canaux comme les providers de modèles (LLM, STT, TTS) doivent rester interchangeables.

```
lab-voice-agent/
├─ backend/
│  ├─ pyproject.toml, uv.lock
│  ├─ src/voicelab/
│  │  ├─ api/       # FastAPI : routes, schémas, auth
│  │  ├─ channels/  # adaptateurs de canaux de chat : slack/ (V1, avec son manifest), autres ensuite
│  │  ├─ agent/     # worker LiveKit Agents
│  │  └─ core/      # config, modèles SQLAlchemy, providers de modèles, services
│  ├─ alembic/
│  └─ tests/
├─ admin/           # Next.js (export statique) + page /join
├─ deploy/
│  ├─ docker-compose.yml
│  ├─ docker-compose.local-models.yml   # Ollama, serveur STT, serveur TTS
│  ├─ livekit.yaml
│  └─ traefik.example.yml
├─ scripts/         # bench_latency.py, export_openapi.py
├─ docs/            # README.fr.md, spike-slack-calls.md, architecture.md, runbook.md
├─ openapi.json
├─ .env.example
└─ Makefile
```

**Configuration.** `pydantic-settings`, tout listé et commenté dans `.env.example` : `APP_ENV`, `PUBLIC_BASE_URL` (HTTPS), `ADMIN_API_KEY`, `DATABASE_URL`, `CORS_ORIGINS`, `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_ALLOWED_USER_IDS`, `LIVEKIT_URL` (interne), `LIVEKIT_PUBLIC_URL` (`wss://`, vue par le navigateur), `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `STT_BASE_URL`, `STT_API_KEY`, `STT_MODEL`, `TTS_BASE_URL`, `TTS_API_KEY`, `TTS_MODEL`, `TTS_VOICE`. Pour OpenRouter : `LLM_BASE_URL=https://openrouter.ai/api/v1` et `LLM_API_KEY` = clé OpenRouter. Les valeurs saisies dans l'admin (`base_url`, modèle, voix) l'emportent sur l'environnement ; les clés ne viennent que de l'environnement.

**Docker Compose**

- Services : `api` (sert aussi l'admin), `agent`, `livekit`. Le profil `local-models` ajoute Ollama, un serveur STT et un serveur TTS.
- Dockerfile de l'API en plusieurs étapes : build Next.js (`pnpm build`), puis image Python avec `out/` copié.
- Healthcheck sur chaque service.

**Réseau et HTTPS (le piège principal).** Le navigateur de l'utilisateur doit atteindre `PUBLIC_BASE_URL` en HTTPS, sinon le micro est refusé, et `LIVEKIT_PUBLIC_URL` en `wss://`. LiveKit demande des ports ouverts (voir sa doc de déploiement) et parfois un serveur TURN. En local, `localhost` suffit pour tester sur la même machine. Pour tester depuis un téléphone ou depuis Slack, utilise un tunnel HTTPS ou le serveur Hetzner de l'utilisateur derrière Traefik (fournis un exemple de labels, non obligatoire). Documente la procédure dans `docs/runbook.md`.

**Makefile.** `make dev` (API et agent en rechargement automatique, admin en `next dev`), `make up`, `make test`, `make lint`, `make openapi`, `make gen-api`, `make build-admin`, `make bench`.

## 10. Phases de livraison

Le travail avance par phases séparées par des gates : la Phase 0 est un go/no-go, car tout le lab repose sur le comportement réel de la Calls API de Slack.

| Phase | Livrables | Gate pour passer à la suivante |
| --- | --- | --- |
| 0. Spike Slack | Manifest, mini script (`calls.add` + carte d'appel), page `/join` minimale reliée à une room LiveKit de test, `docs/spike-slack-calls.md` avec les 6 réponses de la section 2 et des captures d'écran | Questions 1 et 2 réussies. Sinon, stop et rapport |
| 1. Socle | Repo, config, base et migrations, auth, `/v1/status`, `/openapi.json`, Scalar, CI (ruff, pyright, pytest, contrôle de `openapi.json`) | Scalar liste tous les endpoints du socle, CI verte |
| 2. Voix sans Slack | Compose avec `livekit`, worker `agent`, `POST /v1/calls`, `join`, page `/join`, profil `cloud-start`, transcriptions en base, métriques de latence | Appel de 2 minutes cohérent en français depuis la page `/join`, latences consignées |
| 3. Slack complet | `/callme`, appel sortant, événements, synchronisation des participants et de la fin d'appel, allowlist | Scénarios A à C de la section 11 |
| 4. Admin | Toutes les pages de la section 8, export statique servi par l'API | Scénarios D, E et F |
| 5. Local | Profil `local` (Ollama, STT, TTS), presets, `bench_latency.py`, tableau comparatif cloud et local | Un appel complet en profil `local`, ou un rapport qui explique le blocage matériel |
| 6. Optionnel | Interface `Brain` HTTP pour brancher l'agent existant de l'utilisateur, documentation | Validation de l'utilisateur |

**À la fin de chaque phase.** Commits atomiques, README et `docs/` à jour, résumé de dix lignes maximum à l'utilisateur : ce qui marche, ce qui échoue, la décision à prendre. Si une gate échoue, arrête-toi et rapporte au lieu de contourner.

## 11. Critères d'acceptation et tests

Le lab est réussi quand les sept scénarios suivants passent sur le workspace Slack de test de l'utilisateur, chacun avec une preuve (capture ou log) rangée dans `docs/`.

| # | Scénario | Résultat attendu |
| --- | --- | --- |
| A | `/callme` dans un canal, clic sur la carte, 2 minutes de conversation en français, raccrochage | Statut `completed`, durée renseignée, transcription visible dans l'admin, `calls.end` envoyé |
| B | `POST /v1/calls` depuis Scalar, avec un `reason` | Carte dans le DM de l'utilisateur, l'agent annonce le motif à son arrivée |
| C | Appel non rejoint pendant 60 secondes, puis appel refusé | Statuts `missed` puis `rejected`, aucune room ouverte ni appel orphelin |
| D | Changement du LLM dans l'admin (OpenRouter vers Ollama) | L'appel suivant utilise le nouveau modèle sans redémarrage |
| E | `pnpm build` | Le dossier `out/` suffit : toutes les pages fonctionnent sans Node, aucune requête vers un serveur Next |
| F | Contrat d'API | `openapi.json` à jour et valide, Scalar affiche tous les endpoints, client TypeScript régénéré sans diff |
| G | Sécurité | Clé d'admin invalide : 401. Clé de join réutilisée ou expirée : 410. Aucun secret dans les logs ni dans le bundle (vérifié par `grep`) |

**Tests automatisés**

- `pytest` : services, fabrique de providers, clé de join (usage unique, expiration), machine d'états des appels.
- Tests d'API avec `httpx.AsyncClient` : authentification, erreurs `problem+json`, pagination.
- Handlers Slack avec payloads de fixtures et `WebClient` simulé.
- Agent : logique testée sans audio (outils, prompt, fin de session). Utilise les outils de test de LiveKit Agents si la doc les décrit.
- Smoke test Playwright sur l'export statique (optionnel).
- CI : `ruff`, `pyright`, `pytest`, contrôle de `openapi.json`, `pnpm lint` et `pnpm build`.

**Observabilité.** Logs JSON corrélés par `call_id`. Par appel : latence STT, LLM (premier token) et TTS (premier octet), interruptions, durée. Ces métriques s'affichent sur la page de détail d'un appel et alimentent `bench_latency.py`.

## 12. Règles de travail

Lis ce document en entier avant d'agir, pose au plus trois questions bloquantes, puis avance.

**Démarche**

- Respecte l'ordre des phases et les gates. Rapporte honnêtement les échecs : un échec documenté vaut mieux qu'un contournement.
- Ne devine pas les API. Avant d'écrire du code qui dépend de Slack (Calls API), LiveKit Agents, `scalar-fastapi`, OpenRouter, Ollama ou de l'export statique de Next.js, lis la documentation officielle courante et note les URLs consultées dans `docs/`.
- Épingle toutes les dépendances (`uv.lock`, `pnpm-lock.yaml`).
- Reste minimal : pas de multi-tenant, pas d'abstraction spéculative, code typé et testé. Commits atomiques et conventionnels, en anglais.
- Tout changement de stack ou de périmètre se discute avec l'utilisateur avant d'être fait.

**Sécurité**

- Aucun secret commité ; `.env` dans `.gitignore`. Ne logge jamais un token, une clé ou une transcription.
- Ne désactive jamais la vérification TLS ni celle des signatures Slack et LiveKit.
- Les clés de join sont à usage unique et expirent en 5 minutes ; les tokens LiveKit sont de courte durée.
- Les transcriptions sont des données personnelles : rétention configurable, suppression possible depuis l'API et l'admin.

**À ne pas faire**

- Piloter Slack avec un compte utilisateur automatisé ou un navigateur pour contourner l'absence d'API de huddles.
- Dépendre de la Google Meet Media API, dont l'arrêt est annoncé pour le 15 janvier 2027.
- Ajouter la voix par téléphone (PSTN) : hors périmètre.

**À demander à l'utilisateur au démarrage**

1. Un workspace Slack de test où il peut installer une app et créer une slash command.
2. Une clé OpenRouter et le modèle souhaité (sinon, propose un modèle rapide avec appel d'outils).
3. Un moyen d'avoir du HTTPS public : domaine et serveur Hetzner derrière Traefik, ou tunnel.
4. Son matériel pour le profil local (GPU, CPU, RAM) et l'URL d'un éventuel serveur Ollama déjà en place.
5. Le fournisseur STT et TTS de la V1, si OpenRouter n'en propose pas.
