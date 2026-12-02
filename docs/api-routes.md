# Routes de configuration : status, agent, providers, settings

Ce document décrit les routes `/v1` ajoutées par les tickets T-022 (`voicelab/api/status.py`, `agent.py`, `providers.py`, `app_settings.py`) et T-024 (test réel d'un fournisseur). Le socle (authentification, erreurs problem+json, registre) est dans [api-foundation.md](api-foundation.md). Les routes d'appels (`/v1/calls`, join public, webhook LiveKit) sont dans [calls-api.md](calls-api.md).

Toutes les routes passent par `v1_router(...)` : `Authorization: Bearer <ADMIN_API_KEY>` obligatoire, réponses `401` et `422` documentées en `application/problem+json`. Chaque opération a un `operation_id` camelCase fixe, un `summary`, un tag et des exemples de modèles.

| Méthode | Chemin | `operationId` | Tag |
| --- | --- | --- | --- |
| GET | `/v1/status` | `getStatus` | status |
| GET | `/v1/agent` | `getAgent` | agent |
| PUT | `/v1/agent` | `updateAgent` | agent |
| GET | `/v1/providers` | `listProviders` | providers |
| GET | `/v1/providers/{kind}` | `getProvider` | providers |
| PUT | `/v1/providers/{kind}` | `updateProvider` | providers |
| POST | `/v1/providers/{kind}/test` | `testProvider` | providers |
| GET | `/v1/settings` | `getSettings` | settings |
| GET | `/v1/channels/{channel}/users` | `searchChannelUsers` | channels |

## `GET /v1/status`

Répond toujours `200` : une dépendance en panne est signalée dans le corps (page d'accueil de l'admin).

- `api` : `version`, `uptime_s` (depuis la création de l'application), `database_ok` (`SELECT 1`).
- `livekit.reachable` : même sonde que `/readyz` (`get_livekit_probe`, délai de 2 s). Aucune URL n'est renvoyée.
- `channels` : liste `[{name, connected: bool|null, detail}]` fournie par l'interface `ChannelStatusProvider` (`voicelab/core/channel_status.py`). Depuis T-040, `RegistryChannelStatuses` (installé par `create_app` comme dépendance `get_channel_status_provider`) interroge chaque adaptateur du registre (le canal de développement `web` est omis) : Slack apparaît `connected: true` (`socket mode`), `false` (`connecting`, `disconnected`, `error: <code Slack>`) ou `null` avec `not_configured` quand les jetons manquent (voir [slack-adapter.md](slack-adapter.md)). `connected: null` signifie inconnu ou non configuré. Une erreur d'un adaptateur donne une entrée `status_unavailable`.
- `providers` : pour `llm`, `stt`, `tts` : `key_present` (booléen, lu dans l'environnement) et `last_test` (champ `provider_config.last_test`, écrit par `POST /v1/providers/{kind}/test` ; voir la forme stockée plus bas).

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

Réponse : `kind`, `preset`, valeurs stockées, `key_present` (`LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY` définie ou non), `effective` (valeurs résolues par `core/providers/resolve.py` : base de données, sinon environnement, sinon défaut du preset ; une ligne absente vaut `cloud-start`), `warning` (texte ou `null` : preset `local` écrasé par un `LLM_BASE_URL` non local de l'environnement), `last_test`, `updated_at`.

## `POST /v1/providers/{kind}/test`

Envoie une vraie requête au fournisseur configuré (valeurs effectives : base de données, sinon environnement) et renvoie le résultat. Code : `voicelab/core/providers/probe.py` (sans dépendance FastAPI), route dans `voicelab/api/providers.py`.

| `kind` | Requête | Succès |
| --- | --- | --- |
| `llm` | `POST {base_url}/chat/completions`, `max_tokens: 8`, `stream: true`, un message utilisateur très court | `200` et au moins un événement de flux valide (ou une réponse JSON avec `choices`) |
| `stt` | `POST {base_url}/audio/transcriptions`, multipart : `file` (WAV de 0,5 s, tonalité à 440 Hz générée en mémoire avec le module `wave`, aucun fichier binaire dans le dépôt), `model`, `response_format=json` | `200` et corps JSON avec `text` (ou texte brut). Une transcription vide est un succès : une tonalité n'est pas de la parole, l'essentiel est que le point d'accès réponde |
| `tts` | `POST {base_url}/audio/speech`, JSON : `model`, `voice`, `input` (courte phrase en français), `response_format=pcm` | `200`, type de contenu audio, au moins un octet |

`base_url` est jointe sans doublon de barre (`https://h/v1`, `https://h/v1/` et `https://h/v1//` donnent le même chemin). Si `base_url`, `model` (ou `voice` pour `tts`) manque, aucune requête n'est envoyée : `ok: false` avec un message explicite.

Mesures : `latency_ms` (durée totale de la sonde, arrondie) et `first_byte_ms` (premier jeton du flux pour `llm`, premier octet audio pour `tts` ; `null` pour `stt` ou une réponse non diffusée). `first_byte_ms` inclut le temps de connexion et de négociation TLS.

**Un fournisseur en échec n'est pas une erreur HTTP** : la sonde elle-même a fonctionné, la réponse est `200` avec `ok: false` et `error` assaini. `502` et `504` ne sont pas utilisés. Les erreurs possibles : `401` (jeton admin), `422` (`kind` inconnu), `409` (`conflict`) si un test du même `kind` est déjà en cours (un seul test à la fois par `kind`, pour ne pas marteler le fournisseur ; les autres `kind` ne sont pas bloqués).

### Clé d'API

La clé est lue dans l'environnement selon le `kind` (`LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY`) et n'est envoyée, en `Authorization: Bearer`, qu'à la `base_url` de ce `kind`. Si aucune clé n'est définie, la requête est quand même envoyée, sans en-tête `Authorization` (un serveur local n'en demande pas) et `detail` indique `key absent: no Authorization header sent` : c'est une information, pas une erreur. La clé n'apparaît ni dans la réponse, ni dans `last_test`, ni dans les logs.

### Sécurité

- `base_url` est choisie par l'administrateur et peut viser un hôte interne volontairement (Ollama local, Speaches, Kokoro sur le réseau Docker). Aucune liste d'hôtes autorisés n'est appliquée : seul l'administrateur authentifié peut déclencher un test.
- **Les redirections ne sont jamais suivies** (`follow_redirects=False`) : un `3xx` donne `ok: false` (`HTTP 307 Temporary Redirect (redirect not followed)`). La clé ne peut donc pas être envoyée à un autre hôte.
- Le client des sondes n'utilise pas les variables d'environnement de proxy (`trust_env=False`) : la requête, et donc la clé, va directement à la `base_url` configurée et jamais à un proxy.
- `Accept-Encoding: identity` est envoyé et une réponse compressée est refusée (`unsupported content encoding`) : les plafonds d'octets s'appliquent aux octets reçus, pas à une taille décompressée.
- Le verrou « un test à la fois par `kind` » est propre au processus (en mémoire) : avec plusieurs processus API, deux tests du même `kind` peuvent se chevaucher.
- Messages d'erreur assainis, jamais le corps de la réponse, une URL ou le message d'une exception : `HTTP <code> <phrase standard>`, `timeout`, `connection failed`, `network error (<classe>)`, `malformed JSON response`, `response too large`, etc.
- Délais : connexion 5 s, total 30 s par sonde. Corps JSON/texte et flux LLM limités à 1 Mio au total et 64 Kio par ligne de flux (le découpage en lignes est fait à la main sur des morceaux d'octets, pour qu'une ligne sans fin ne consomme pas la mémoire) ; l'audio est lu en flux et compté, la lecture s'arrête à 2 Mio (`detail` indique `read capped`), jamais de tampon non borné.

### Forme stockée (`provider_config.last_test`)

Le résultat est écrit tel quel avec `model_dump(mode="json")` (`ProviderTestResult`, `voicelab/core/providers/results.py`) :

```json
{
  "ok": true,
  "latency_ms": 420,
  "first_byte_ms": 180,
  "at": "2026-01-01T10:00:00Z",
  "error": null,
  "detail": "api key present; 2 stream chunk(s)"
}
```

- `ok` booléen ; `latency_ms` et `first_byte_ms` entiers (millisecondes, arrondis) ou `null` ; `at` date UTC ISO 8601 ; `error` chaîne assainie ou `null` ; `detail` information libre ou `null`.
- Le lecteur `parse_last_test` est tolérant : une valeur qui n'est pas un objet, ou aux types invalides, se lit `null` ; une latence flottante déjà stockée est arrondie ; les champs inconnus sont ignorés (jamais relayés).
- La ligne `provider_config` du `kind` est créée si elle manque (préréglage `cloud-start`, comme la vue par défaut). L'écriture est un seul `UPDATE` de `last_test` (insertion seulement si aucune ligne n'existe, avec reprise en cas de course) : un `PUT` concurrent n'est jamais écrasé et `updated_at` n'est **pas** modifié, il reste la date du dernier changement de configuration.
- Si `base_url`, `model` ou `voice` effectifs changent pendant le test, le résultat n'est pas stocké : il est renvoyé avec la mention `configuration changed during the test, result not stored` dans `detail`.
- La colonne `last_test` est du JSON simple : une valeur non-objet déjà présente en base se charge (lue `null`) au lieu de faire échouer le chargement de la ligne.
- Le résultat est visible dans `GET /v1/providers`, `GET /v1/providers/{kind}` et `GET /v1/status`.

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
- API OpenAI, transcription audio (champs multipart `file`, `model`, `response_format`) : https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create
- API OpenAI, synthèse vocale (`model`, `input`, `voice`, `response_format` dont `pcm`) : https://developers.openai.com/api/reference/resources/audio/subresources/speech/methods/create
- OpenRouter, présentation de l'API (base `https://openrouter.ai/api/v1`, `Authorization: Bearer`) : https://openrouter.ai/docs/api-reference/overview ; complétions de chat (`max_tokens`, `stream`) : https://openrouter.ai/docs/api-reference/chat-completion. OpenRouter propose aussi `POST /audio/transcriptions` (JSON `input_audio` ou multipart `file`) et `POST /audio/speech`, d'après sa spécification https://openrouter.ai/openapi.json (constaté dans `paths`) ; la page de présentation ne les mentionne pas.
- Ollama, compatibilité OpenAI (`/v1/chat/completions`, `/v1/audio/speech` en WAV ou PCM, `/v1/audio/transcriptions`, clé ignorée en local) : https://docs.ollama.com/api/openai-compatibility (l'ancien chemin `docs/openai.md` du dépôt https://github.com/ollama/ollama renvoie 404 ; la page à jour est celle-ci)
- Speaches (serveur compatible OpenAI, `POST /v1/audio/transcriptions` avec `file` et `model`) : https://speaches.ai/usage/speech-to-text/
- Kokoro-FastAPI (`POST /v1/audio/speech` : `model`, `input`, `voice`, `response_format` dont `pcm`) : https://github.com/remsky/Kokoro-FastAPI
- httpx, délais (`connect`, `read`, `write`, `pool` ; le délai de lecture s'applique à chaque morceau, d'où le plafond global de 30 s) : https://www.python-httpx.org/advanced/timeouts/
