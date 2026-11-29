# Routes de configuration : status, agent, providers, settings

Ce document décrit les routes `/v1` ajoutées par le ticket T-022 (`voicelab/api/status.py`, `agent.py`, `providers.py`, `app_settings.py`). Le socle (authentification, erreurs problem+json, registre) est dans [api-foundation.md](api-foundation.md).

Toutes les routes passent par `v1_router(...)` : `Authorization: Bearer <ADMIN_API_KEY>` obligatoire, réponses `401` et `422` documentées en `application/problem+json`. Chaque opération a un `operation_id` camelCase fixe, un `summary`, un tag et des exemples de modèles.

| Méthode | Chemin | `operationId` | Tag |
| --- | --- | --- | --- |
| GET | `/v1/status` | `getStatus` | status |
| GET | `/v1/agent` | `getAgent` | agent |
| PUT | `/v1/agent` | `updateAgent` | agent |
| GET | `/v1/providers` | `listProviders` | providers |
| GET | `/v1/providers/{kind}` | `getProvider` | providers |
| PUT | `/v1/providers/{kind}` | `updateProvider` | providers |
| GET | `/v1/settings` | `getSettings` | settings |

## `GET /v1/status`

Répond toujours `200` : une dépendance en panne est signalée dans le corps (page d'accueil de l'admin).

- `api` : `version`, `uptime_s` (depuis la création de l'application), `database_ok` (`SELECT 1`).
- `livekit.reachable` : même sonde que `/readyz` (`get_livekit_probe`, délai de 2 s). Aucune URL n'est renvoyée.
- `channels` : liste `[{name, connected: bool|null, detail}]` fournie par l'interface `ChannelStatusProvider` (`voicelab/core/channel_status.py`). Aucun adaptateur n'existe : la liste est vide. T-040 (Slack) surcharge la dépendance `get_channel_status_provider`. `connected: null` signifie inconnu ou non configuré. Une erreur du fournisseur donne une entrée `status_unavailable`.
- `providers` : pour `llm`, `stt`, `tts` : `key_present` (booléen, lu dans l'environnement) et `last_test` (champ `provider_config.last_test`, écrit par T-024 ; seuls `ok`, `latency_ms`, `at`, `error` sont relayés).

Les logs de dépendance en échec ne contiennent que le nom de la classe de l'exception.

## `GET` et `PUT /v1/agent`

Un seul profil (`id = default`). `PUT` remplace tous les champs (aucun champ n'est optionnel, pas de champ inconnu) et rafraîchit toujours `updated_at`, même si rien ne change.

| Champ | Règle |
| --- | --- |
| `name` | 1 à 100 caractères, espaces de bord retirés |
| `language` | `fr` ou `en` (`AgentLanguage`) |
| `system_prompt` | 1 à 20000 caractères |
| `greeting` | 1 à 1000 caractères |
| `max_duration_s` | 30 à 3600 (`MAX_DURATION_MIN_S`, `MAX_DURATION_MAX_S`) |
| `tools` | sous-ensemble des outils connus ; doublons fusionnés ; outil inconnu refusé |

Les outils connus sont les membres de `AgentTool` dans `voicelab/core/agent_profile.py` (`end_call`, `get_current_time`) : ajouter un outil = ajouter un membre. Les erreurs de validation sont des `422` dont la liste `errors` ne contient que `loc`, `msg`, `type` (jamais la valeur envoyée).

## `GET /v1/providers`, `GET` et `PUT /v1/providers/{kind}`

`kind` est l'énumération `llm | stt | tts` ; toute autre valeur donne `422` (`validation_error`).

Corps du `PUT` (remplacement complet, `extra = forbid`) :

- `preset` : `cloud-start`, `local`, `mixed` ou `custom` (`ProviderPreset`).
- `base_url` : `http` ou `https` uniquement, sans identifiants (`user:pass@`), sans query ni fragment, 500 caractères au plus ; normalisée (schéma et hôte en minuscules, barre finale retirée) ; vide ou `null` devient `NULL` (repli sur l'environnement).
- `model`, `voice` : vides devenant `NULL`. `voice` est refusée (`422`) pour `llm` et `stt`.
- **Aucun champ de clé d'API** : `api_key` ou tout autre champ inconnu est refusé, et aucune réponse n'en contient.

Réponse : `kind`, `preset`, valeurs stockées, `key_present` (`LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY` définie ou non), `effective` (valeurs résolues par `core/providers/resolve.py` : base de données, sinon environnement, sinon défaut du preset ; une ligne absente vaut `cloud-start`), `last_test`, `updated_at`.

## `GET /v1/settings`

Lecture seule, depuis l'environnement : `app_version`, `app_env`, `public_base_url`, `livekit_public_url` (identifiants d'URL retirés par précaution), `transcript_retention_days`, `channel_allowlist` (`SLACK_ALLOWED_USER_IDS`) et `slack` (`bot_token`, `app_token`, `signing_secret` : booléens de présence, jamais les valeurs).

## Prise en compte immédiate

Aucune de ces valeurs n'est mise en cache : chaque requête ouvre sa session et relit la base. Le worker de l'agent relit de la même façon `agent_profile` et `provider_config` au début de chaque appel (voir brief, section 5). Le test `test_changes_visible_to_a_fresh_session` vérifie qu'un `PUT` est visible depuis une session neuve.

## Sources

- FastAPI, modèle de réponse et type de retour : https://fastapi.tiangolo.com/tutorial/response-model/
- FastAPI, exemples (`json_schema_extra`, `Body(openapi_examples=...)`) : https://fastapi.tiangolo.com/tutorial/schema-extra-example/
- FastAPI, `operation_id`, `summary` : https://fastapi.tiangolo.com/advanced/path-operation-advanced-configuration/
- FastAPI, tags et configuration des opérations : https://fastapi.tiangolo.com/tutorial/path-operation-configuration/
- Pydantic, validateurs de champ et `extra="forbid"` : https://docs.pydantic.dev/latest/concepts/validators/
- RFC 9457, problem details : https://www.rfc-editor.org/rfc/rfc9457.html
