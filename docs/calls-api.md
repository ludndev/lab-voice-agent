# API des appels : routes `/v1/calls`, échange de clé de join, webhook LiveKit

Ce document décrit le ticket T-031 : `voicelab/api/calls.py` (routes protégées), `join.py` (route publique), `webhooks.py` (route publique), `ratelimit.py`, `core/services/call_metrics.py`. Le service sous-jacent est dans [calls-service.md](calls-service.md), les effets de bord LiveKit dans [livekit-integration.md](livekit-integration.md), le socle (authentification, problem+json) dans [api-foundation.md](api-foundation.md).

| Méthode | Chemin | `operationId` | Tag | Accès |
| --- | --- | --- | --- | --- |
| POST | `/v1/calls` | `createCall` | calls | Bearer |
| GET | `/v1/calls` | `listCalls` | calls | Bearer |
| GET | `/v1/calls/{call_id}` | `getCall` | calls | Bearer |
| POST | `/v1/calls/{call_id}/hangup` | `hangupCall` | calls | Bearer |
| DELETE | `/v1/calls/{call_id}/transcript` | `deleteTranscript` | calls | Bearer |
| POST | `/v1/calls/{call_id}/join` | `joinCall` | calls | **public** (clé de join dans le corps) |
| POST | `/webhooks/livekit` | `receiveLivekitWebhook` | webhooks | **public** (signature LiveKit) |

**Routes publiques (sans `Authorization: Bearer`)** : exactement ces deux, plus `/healthz`, `/readyz`, `/scalar`, `/openapi.json` et les fichiers statiques. Les deux routes d'appels déclarent `security: []` dans OpenAPI ; la liste `PUBLIC_ROUTES` du test de garde reste inchangée (`POST /v1/calls/{call_id}/join`), le webhook est hors de `/v1`.

## `POST /v1/calls`

Corps (`extra = forbid`) : `channel` (`^[a-z][a-z0-9_-]{0,15}$`), `user_id` (1 à 64 caractères, sans espace ni caractère de contrôle), `conversation_id` (facultatif, mêmes règles ; absent = message privé), `reason` (facultatif, 200 caractères au plus, sans retour à la ligne ni caractère de contrôle).

Enchaînement : `CallService.start_call` (appel `ringing`, room, dispatch, clé de join, `Channel.register_call`), `schedule_missed_timer`, puis `Channel.post_call_card(channel_call_id, user_id, conversation_id, fallback_url)` ; `fallback_url` vaut la `join_url` seulement quand `channel_call_id` est `None` (mode bouton). Réponse `201` : l'appel (`CallOut`) et `join_url`. **C'est le seul endroit où la clé apparaît** ; la réponse est `Cache-Control: no-store` (avec `Pragma: no-cache`). **Pas d'idempotence** : envoyer deux fois la même requête crée deux appels et deux cartes (le client ne doit pas rejouer un `POST` dont il n'a pas reçu la réponse sans vérifier `GET /v1/calls`). La clé n'est ni journalisée ni enregistrée dans les événements.

| Cas | Statut | `code` |
| --- | --- | --- |
| validation | 422 | `validation_error` |
| canal inconnu (ou `web` en production) | 422 | `unknown_channel` |
| utilisateur hors liste (`is_user_allowed`) | 403 | `user_not_allowed` |
| création de room ou dispatch en échec | 503 | `room_failed` (`dispatch_failed` est mappé aussi, au cas où le service le laisserait remonter) |
| `register_call` ou carte en échec | 502 | `channel_failed` |

Dans les cas 502 et 503 l'appel est enregistré `failed` (événement `call.failed`, `stage` = `room`, `dispatch`, `register_call` ou `post_card`), la room est supprimée et, si un appel existe côté canal, `end_call` est appelé, en arrière-plan. La réponse ne contient jamais le message de l'exception (seul son nom de classe va dans l'événement). L'identifiant de l'appel en échec n'est pas renvoyé : il se retrouve dans `GET /v1/calls?status=failed`.

## `GET /v1/calls`

`limit` 1 à 100 (20 par défaut), `cursor` opaque, `status` (énumération, répétable). Tri : plus récent d'abord, sur l'identifiant ULID. Le curseur encode l'identifiant du dernier élément (`id < curseur`) : les appels créés pendant la lecture n'apparaissent pas dans les pages suivantes et ne décalent rien. Réponse : `{items, next_cursor}` (`next_cursor` nul sur la dernière page ; pas de total). Curseur invalide : `422 invalid_cursor`. Les éléments ne contiennent jamais de clé ni de `join_url`.

## `GET /v1/calls/{call_id}`

L'appel, `events` (au plus 2000, par date puis identifiant : deux événements de la même milliseconde peuvent être permutés), `transcript` (au plus 2000 tours, par `at_ms`), `latency` (calculée sur les événements `turn.latency`, 2000 au plus) et `truncated` (vrai si `events` ou `transcript` ont été coupés). `duration_s` est nul tant que l'appel n'est pas terminé. Inconnu : `404 call_not_found`. Les événements sont lus par colonnes : une charge qui n'est pas un objet JSON ne fait pas échouer la route (elle est lue `{}`).

### Métriques de latence

Source : événements `CallEvent` de type `turn.latency`, un par tour de parole, écrits par l'agent (T-034). Charge utile :

```json
{"turn": 3, "stt_ms": 180, "llm_first_token_ms": 420, "tts_first_byte_ms": 150, "interrupted": false}
```

Lecture défensive (`core/services/call_metrics.py`) : une charge qui n'est pas un objet est ignorée ; une mesure absente, négative, non numérique ou NaN vaut `null` ; un `turn` invalide est remplacé par le rang ; seul `interrupted: true` compte comme interruption. `latency` : `turn_count`, `interrupted_count`, moyennes `avg_stt_ms`, `avg_llm_first_token_ms`, `avg_tts_first_byte_ms` (nulles sans mesure) et `turns`. Sans événement : tout est vide ou nul.

## `POST /v1/calls/{call_id}/hangup`

`ringing` devient `missed` (événement `call.cancelled`), `active` devient `completed` (événement `call.hangup`, durée renseignée). La transition est validée avant la réponse ; la suppression de la room et `Channel.end_call` partent en arrière-plan (`finish_call(..., background=True)`), donc un LiveKit lent ne bloque pas la requête. **Choix : idempotent.** Un appel déjà terminé renvoie `200` avec son état, sans effet de bord (pas de `409`) : un double clic ou une relance après erreur réseau n'est pas une erreur. En cas de course (l'appel change d'état entre la lecture et la transition), jusqu'à 3 tentatives. Inconnu : `404 call_not_found`.

## `DELETE /v1/calls/{call_id}/transcript`

Supprime les tours de transcription (chemin manuel ; la purge automatique est décrite dans [transcripts.md](transcripts.md)). `204`, idempotent. Un événement `transcript.deleted` (`{"turns": n}`, jamais de texte) n'est écrit que si des tours ont été supprimés. Inconnu : `404`.

## `POST /v1/calls/{call_id}/join` (public)

Corps `{"key": "..."}` (la clé n'est jamais dans l'URL de cette API : la page `/join` lit `k` dans sa propre adresse puis la poste). La clé est consommée atomiquement (`consume_join_key`, une seule requête SQL, usage unique). Réponse `200` : `{livekit_url, token, identity, room, expires_in}` avec `livekit_url = LIVEKIT_PUBLIC_URL`, token de `mint_join_token` (micro seulement, 5 minutes) et `Cache-Control: no-store`.

- **Un seul échec public** : `410 join_gone` pour appel inconnu, mauvaise clé, clé d'un autre appel, clé utilisée, clé expirée, appel terminé. Même corps (à `instance` près), mêmes en-têtes (`Cache-Control: no-store`, `Pragma: no-cache`), mêmes requêtes SQL : aucune différence observable dans la réponse. La raison précise (`join_key_invalid`, `join_key_used`, `join_key_expired`) n'est que dans les journaux (`join_refused`), sans la clé. Le temps de réponse n'est pas rendu constant (le succès émet un token) ; les cas d'échec exécutent les mêmes requêtes. Sémantique HTTP 410 (RFC 9110) : ressource disparue, sans adresse de remplacement.
- Corps mal formé (champ absent, champ en trop, clé de plus de 2048 caractères) : `422`, sans lien avec la validité d'une clé.
- **Validation d'abord, budget d'échecs ensuite.** La clé est toujours examinée en premier (un seul `UPDATE` indexé) : une requête qui présente une clé valide n'est **jamais** refusée par un limiteur. Seules les tentatives **échouées** sont comptées, par adresse cliente (120 par minute ; les clients IPv6 sont regroupés par /64) et par identifiant d'appel **demandé**, qu'il existe ou non (30 par minute, clé de taille fixe : empreinte SHA-256 tronquée de l'identifiant, quelle que soit sa longueur) ; au-delà, une tentative échouée reçoit `429 too_many_requests` (avec `Retry-After`) au lieu de `410`. Un flot de requêtes invalides depuis une adresse partagée (le conteneur Traefik) ne peut donc pas empêcher les visiteurs légitimes d'entrer, et la réponse d'échec ne dit rien de la clé. Le même budget s'applique à un appel existant, inconnu ou mal formé : le passage à `429` survient à la même tentative, aucun écart n'est observable (testé sur 60 requêtes). Au plus 10 000 compteurs par limiteur, au plus `limite + 1` horodatages par compteur, éviction par l'ancien bout de la table en temps constant amorti (compteurs expirés d'abord, sinon le moins récemment touché). **Avertissement multi-workers** : les compteurs sont propres à chaque processus (N workers = N fois le budget). La protection contre une inondation massive est le rôle du middleware de limitation de débit de Traefik (à prévoir en T-037 et T-071).
- **Adresse cliente et proxy** : `TRUSTED_PROXY_IPS` (liste d'IP ou de CIDR séparés par des virgules, vide par défaut ; chaque entrée est validée au démarrage avec `ipaddress.ip_network`, `*`, les noms d'hôte et les valeurs mal formées sont refusés avec une erreur claire). Vide : uvicorn est lancé avec `proxy_headers=False`, les en-têtes `X-Forwarded-*` sont ignorés et le client est le pair de la socket (uvicorn fait sinon confiance à `127.0.0.1` et `::1` par défaut : un client local pourrait choisir son adresse). Renseignée : `proxy_headers=True` et `forwarded_allow_ips` limité à cette liste. À régler avec le réseau du proxy en T-037.
- La clé est consommée et le token est signé dans la **même transaction** : si la signature échouait (improbable, signature locale), la transaction est annulée et la clé n'est pas brûlée.
- L'appel reste `ringing` : c'est le webhook `participant_joined` qui le passe `active`. Si le minuteur de 60 s expire avant la connexion, l'appel est `missed` et la room supprimée.
- Le corps de la requête n'est jamais journalisé (les erreurs de validation n'en contiennent pas la valeur). CORS inchangé.

## Webhook LiveKit : `POST /webhooks/livekit`

**URL à mettre dans `deploy/livekit.yaml` (câblée en T-037)** : `webhook.urls: ["http://api:8000/webhooks/livekit"]` (réseau Docker interne ; adapter l'hôte et le port à l'API) avec `webhook.api_key` égal à `LIVEKIT_API_KEY` : LiveKit signe chaque requête avec cette clé et son secret. L'API vérifie avec `LIVEKIT_API_KEY` / `LIVEKIT_API_SECRET`.

Authentification : en-tête `Authorization` = JWT (sans préfixe `Bearer`, qui est toléré) signé HS256 avec le secret LiveKit, émetteur = clé d'API, `exp` obligatoire (marge de 60 s, valeur par défaut de la bibliothèque), claim `sha256` = base64 du SHA-256 des octets **bruts** du corps (type de contenu `application/webhook+json`). Vérification avec `TokenVerifier` du paquet installé `livekit-api` ; le hachage est comparé en temps constant sur les octets reçus, avant tout décodage JSON : un JSON reformaté avec le même contenu est refusé.

| Cas | Réponse |
| --- | --- |
| signature absente, invalide, expirée, mauvais secret ou mauvaise clé, hachage différent | `401 unauthorized`, détail fixe, rien sur la cause |
| corps de plus de 64 Kio | `413 payload_too_large` (contrôle de `Content-Length` puis lecture bornée) |
| signature valide, JSON invalide ou pas un objet | `400 invalid_payload` |
| tout le reste | `200 {"ok": true}` |

Événements (identité utilisateur `user-<call_id>`, room `call-<call_id>` qui doit correspondre à `Call.room_name`) :

- `participant_joined` : `CallLifecycle.mark_active` annule le minuteur puis `ringing -> active` (compare-and-set, un seul gagnant même si l'événement arrive deux fois en parallèle) ; `Channel.add_participant` en arrière-plan si `channel_call_id` n'est pas nul.
- `participant_left` : ignoré si `disconnect_reason` vaut `DUPLICATE_IDENTITY` ou `MIGRATION` (l'ancienne connexion d'une identité qui s'est reconnectée), ou si son `sid` n'est pas celui de la session la plus récente de l'appel. Une seule ligne `participant.session` (`{sid, joined_ms}`) est gardée par appel : elle ne change que pour une session dont `joined_at` (LiveKit, en ms ; l'heure de réception seulement si l'événement n'en porte pas) est strictement plus récent, donc un rejeu ou un événement arrivé dans le désordre (`joined` B avant `joined` A) ne la fait pas reculer et une boucle de reconnexions ne fait pas grossir la base. Sinon : `completed` via `finish_call(background=True, remove_participant=True)` (`remove_participant` puis `end_call`). Si l'appel est encore `ringing` (événement `joined` perdu ou en retard), il passe d'abord `active` : un utilisateur qui est venu n'est pas `missed`. Un `participant_joined` tardif ne rouvre pas un appel terminé.
- `room_finished` : appel non terminé : `active` devient `completed`, `ringing` devient `missed` (personne n'est venu).
- Participants de type agent, autres identités, autres événements, salles ou appels inconnus : `200`, ignorés. Les doublons et les rejeux sont sans effet (machine à états).

Rien dans le corps n'est utilisé avant la vérification. Les journaux contiennent le nom de l'événement et `call_id`, jamais l'en-tête ni le corps.

## Erreurs de domaine vers problèmes HTTP

`api/errors.py` : `DOMAIN_PROBLEMS` associe le `code` d'une `DomainError` à un statut et à un détail fixe (aucune valeur du client n'est recopiée) : `call_not_found` 404, `invalid_transition` 409, `unknown_channel` 422, `user_not_allowed` 403, `channel_failed` 502, `room_failed` et `dispatch_failed` 503. Les codes `join_key_*` n'y figurent pas : le join les convertit en `join_gone`.

## Tests

`backend/tests/test_calls_api.py` et `test_webhooks_api.py` (httpx `ASGITransport`, SQLite temporaire, faux client LiveKit, canal d'enregistrement ; les webhooks sont signés avec `livekit-api` et la clé de test, jamais de JWT en dur) : authentification de chaque route `/v1`, création et ses échecs, pagination (stabilité, bornes, filtre), détail et métriques, hangup (idempotence, sans attendre LiveKit), suppression de transcription, join (réutilisation, expiration à horloge injectée, mauvais appel, 20 requêtes parallèles, limite 429, aucune clé ni token dans les journaux, la base ou les événements), webhook (signature, corps altéré, reformaté, expiré, mauvais secret, trop gros, rejeux, doublons concurrents), scénarios A, B, C et G.

## Sources consultées

- Webhooks LiveKit (événements `participant_joined`, `participant_left`, `room_finished`, JWT dans `Authorization` avec hachage SHA-256 du corps, type `application/webhook+json`, corps brut obligatoire pour la vérification) : https://docs.livekit.io/home/server/webhooks/
- API du paquet installé `livekit-api` (`TokenVerifier`, `WebhookReceiver`, `AccessToken.with_sha256`) : `backend/.venv/lib/python3.12/site-packages/livekit/api/` ; `WebhookReceiver.receive` attend une chaîne, l'API vérifie donc le JWT avec `TokenVerifier` et compare elle-même le hachage aux octets reçus.
- FastAPI, requête brute (`Request.stream()`, lecture des octets avant tout JSON) : https://fastapi.tiangolo.com/advanced/using-request-directly/
- FastAPI, `openapi_extra` : https://fastapi.tiangolo.com/advanced/path-operation-advanced-configuration/
- Pagination par curseur (clé de tri unique et stable, ULID) : https://github.com/ulid/spec
- HTTP 410 Gone : https://www.rfc-editor.org/rfc/rfc9110.html#name-410-gone
- `Cache-Control: no-store` : https://www.rfc-editor.org/rfc/rfc9111.html#name-no-store
- RFC 9457, problem details : https://www.rfc-editor.org/rfc/rfc9457.html
