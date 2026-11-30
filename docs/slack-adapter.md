# Adaptateur Slack (T-040)

Code : `backend/src/voicelab/channels/slack/` (seul endroit du projet qui importe `slack_sdk` et `slack_bolt` ; le test `test_only_the_slack_package_imports_slack_sdk_or_bolt` le vérifie). L'adaptateur implémente l'interface `Channel` ([architecture.md](architecture.md)). Les commandes `/callme` et l'événement `call_rejected` sont le ticket T-041 : ici seul existe le point d'accroche `register_handlers`.

| Fichier | Rôle |
| --- | --- |
| `adapter.py` | `SlackChannel` : cycle de vie (Socket Mode ou HTTP), `register_call`, `post_call_card`, participants, `end_call`, `notify`, `status`, `search_users` |
| `client.py` | client `AsyncWebClient` avec reprises bornées, délai par appel, traduction des erreurs (`SlackFailure`) |
| `blocks.py` | bloc `call`, message avec bouton de repli, échappement mrkdwn |
| `users.py` | annuaire des utilisateurs (`users.list` paginé, cache, recherche locale) |
| `http.py` | gestionnaire HTTP de Bolt (mode `http`) |

## Configuration

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `SLACK_BOT_TOKEN` | vide | jeton `xoxb-` ; sans lui l'adaptateur n'est pas enregistré |
| `SLACK_APP_TOKEN` | vide | jeton `xapp-` (portée `connections:write`), requis en mode `socket` |
| `SLACK_SIGNING_SECRET` | vide | requis en mode `http` |
| `SLACK_MODE` | `socket` | `socket` ou `http` |
| `SLACK_CALL_CREATED_BY` | `requester` | `created_by` de `calls.add` : `requester` (la personne appelée) ou un identifiant Slack fixe (`U...`) |
| `SLACK_CALL_INVITE_USER` | `true` | envoie la personne appelée dans `users` de `calls.add` |

Sans jetons (`SLACK_BOT_TOKEN` + `SLACK_APP_TOKEN` en mode `socket`, `SLACK_BOT_TOKEN` + `SLACK_SIGNING_SECRET` en mode `http`), le canal `slack` n'est pas enregistré, rien ne démarre, et `GET /v1/status` renvoie `{"name": "slack", "connected": null, "detail": "not_configured"}`. Un appel sur le canal `slack` donne alors `422 unknown_channel`.

### Réglages `SLACK_CALL_CREATED_BY` et `SLACK_CALL_INVITE_USER` : à ajuster après la phase 0

Avec un jeton bot, `calls.add` exige `created_by`. Les réponses du spike (Q3 notification mobile, Q5 `call_rejected`) peuvent demander de changer ces deux réglages, sans toucher au code :

| Combinaison | `created_by` | `users` | Quand l'utiliser / risque |
| --- | --- | --- | --- |
| `requester` + `true` (défaut) | la personne appelée | la personne appelée | le plus simple ; si Slack ne fait pas sonner ni ne propose « refuser » à un invité qui est aussi le créateur, Q3 et Q5 seront NON |
| `requester` + `false` | la personne appelée | absent | variante `--no-users` du spike : si l'invité pré-enregistré ne reçoit pas de notification |
| identifiant fixe + `true` | un compte réel fixe (par exemple celui de l'administrateur) | la personne appelée | si Q3/Q5 ne marchent que lorsque créateur et invité diffèrent. Contrepartie : tous les appels apparaissent créés par ce compte, et si cette personne est elle-même appelée on retombe sur le cas précédent |
| identifiant fixe + `false` | compte fixe | absent | dernier recours : la personne n'est ajoutée qu'à la connexion (`calls.participants.add` depuis `Channel.add_participant`) |

Un identifiant fixe invalide donne l'erreur `invalid_created_by` : l'appel passe en mode bouton de repli (voir plus bas) et un avertissement est journalisé à chaque appel.

## Cycle de vie de la connexion

- `start(calls)` ne bloque pas et est idempotent : il lance une tâche de fond. `stop()` l'annule, ferme le gestionnaire (délai de 5 s) et est idempotent.
- La tâche vérifie le jeton (`auth.test`), construit l'application Bolt (`AsyncApp`), appelle les registraires de gestionnaires (`add_handler_registrar`, `register_handlers(app, calls)` : c'est ici que T-041 branchera `/callme`), puis ouvre le Socket Mode (`AsyncSocketModeHandler.connect_async`) avec un délai de 20 s : sans ce délai, `connect_async` réessaie sans fin sur un jeton d'application invalide (comportement lu dans le code du SDK 3.48).
- En cas d'échec : journal `slack_connect_failed` avec le seul code d'erreur, nouvelle tentative avec un recul de 1, 2, 5, 10, 30 puis 60 s. Une panne de Slack n'empêche jamais l'API de démarrer.
- Une fois connecté, les reconnexions (rafraîchissement Slack toutes les quelques heures, coupures réseau) sont gérées par le SDK. `status()` reflète `client.is_connected()` et un `auth.test` mis en cache 60 s.
- Un seul processus et une seule connexion Socket Mode (voir [architecture.md](architecture.md)).
- États de `status()` (jamais d'exception, jamais de secret) : `idle`, `stopped`, `connecting` ou `error: <code>` (`connected: false`), `disconnected`, `error: <code>` après coup (jeton révoqué), `socket mode` ou `http mode` (`connected: true`).

### Mode HTTP

`SLACK_MODE=http` active la route publique `POST /slack/events` (absente du document OpenAPI ; `404` en mode `socket`). L'application Bolt est construite avec `SLACK_SIGNING_SECRET` : Bolt vérifie `X-Slack-Signature` et refuse (401) toute requête non signée, mal signée ou datée de plus de cinq minutes. La vérification n'est jamais désactivée. Les tests signent eux-mêmes les requêtes (HMAC SHA-256 de `v0:<timestamp>:<corps>`) et vérifient la réponse au `url_verification`. Non vérifié sans espace de travail réel : la livraison d'un vrai événement et l'URL de requête côté Slack.

## Méthodes de l'interface

| Méthode | Appel Slack | Détail |
| --- | --- | --- |
| `register_call` | `calls.add` | `external_unique_id` = identifiant de l'appel, `join_url`, `title` (nettoyé : caractères de contrôle retirés, 120 caractères, `<` et `>` neutralisés), `created_by` et `users` selon les réglages. Renvoie `call.id` |
| `post_call_card` | `conversations.open` (si `conversation_id` est `None`) puis `chat.postMessage` | bloc `{"type": "call", "call_id": ...}` ; sans appel Slack (`channel_call_id=None`) : message avec un bouton « Rejoindre l'appel » vers `fallback_url` (jamais journalisée : elle porte la clé de join) |
| `add_participant` / `remove_participant` | `calls.participants.add` / `.remove` | `users=[{"slack_id": ...}]` |
| `end_call` | `calls.end` | `duration` en secondes (jamais négative) |
| `notify` | `chat.postMessage` | texte nettoyé et échappé (`&` `<` `>`) : il ne peut jamais mentionner `@channel` ni une personne |
| `search_users` | `users.list` | voir plus bas |
| `status` | `auth.test` (cache 60 s) + état du socket | |

Échappement : `&` devient `&amp;`, `<` devient `&lt;`, `>` devient `&gt;` (dans cet ordre), donc `<!channel> <@U123> &amp;` est envoyé `&lt;!channel&gt; &lt;@U123&gt; &amp;amp;`. Le motif (`reason`) n'est jamais inséré dans un message par l'adaptateur : il n'arrive que dans le titre de l'appel, nettoyé comme ci-dessus. La réponse `in_channel` du `/callme` (T-041) devra utiliser `escape_mrkdwn`.

## Traduction des erreurs Slack

Toute erreur est réduite à un code court (`[a-z0-9_]`, 64 caractères au plus) dans une `SlackFailure` (sous-classe de `ChannelFailed`, code stable `channel_failed`). Ni jeton, ni URL, ni corps de réponse n'entrent dans le message ou le journal, et l'exception d'origine n'est pas conservée dans `__context__`. `retryable` vaut vrai pour les pannes passagères (`ratelimited`, `rate_limited`, `internal_error`, `fatal_error`, `service_unavailable`, `request_timeout`, `timeout`, `connection_error`).

`register_call` (`calls.add`) :

| Erreur Slack | Résultat |
| --- | --- |
| `not_allowed_token_type`, `missing_scope`, `no_permission`, `not_authorized`, `access_denied`, `enterprise_is_restricted`, `invalid_created_by` | `None` : la plateforme ne peut pas créer l'appel pour cette application, le cœur enregistre le mode bouton de repli (`channel.fallback_mode`) et la carte est un message avec bouton. Un avertissement `slack_calls_add_unavailable` est journalisé |
| `invalid_auth`, `token_revoked`, `token_expired`, `account_inactive`, `not_authed`, `team_access_not_granted`, `user_not_found`, `invalid_arguments`, `channel_not_found`, `ratelimited` (après les reprises), `internal_error`, `fatal_error`, `service_unavailable`, `request_timeout`, délai dépassé, erreur de connexion, tout code inconnu, réponse sans `call.id` | `ChannelFailed` : `CallService.start_call` passe l'appel en `failed` (événement `call.failed`, `stage: register_call`, seul le nom de la classe est enregistré) et l'API répond 502 |

`post_call_card` : toute erreur (`channel_not_found`, `not_in_channel`, `is_archived`, `ratelimited`...) lève `ChannelFailed` ; la route `POST /v1/calls` passe alors l'appel en `failed` (`stage: post_card`). Le repli `in_channel` d'un `/callme` posté dans un canal privé, un groupe ou un DM où l'application n'est pas présente est une affaire de T-041 (il utilise `response_url`, que l'adaptateur n'a pas).

Méthodes « au mieux » (`add_participant`, `remove_participant`, `end_call`) : les états déjà atteints sont un succès silencieux (`inactive_call`, `invalid_call_id`, et `bad_users` y compris quand Slack répond `ok: true` avec ce champ `error`, comportement documenté par Slack). Les autres erreurs lèvent `ChannelFailed` : le cycle de vie les exécute en tâche de fond sous `try/except`, les journalise (nom de classe) et les enregistre en événements `channel.participant_failed` / `channel.end_failed` sans jamais les propager.

`search_users` : `ChannelFailed` (retryable ou non) ; la route répond `503 service_unavailable` pour une panne passagère et `502 channel_failed` sinon (détails fixes, sans code Slack).

## Limites de débit et reprises

Niveaux (docs Slack) : `calls.add`, `calls.end`, `calls.participants.*` et `conversations.open` niveau 3 (50+ par minute) ; `users.list` niveau 2 (20+ par minute) ; `users.info` niveau 4 ; `chat.postMessage` environ 1 message par seconde par canal ; `auth.test` quelques centaines par minute.

`build_web_client` configure `AsyncWebClient` avec un délai de 5 s par requête et deux gestionnaires de reprise du SDK : `AsyncRateLimitErrorRetryHandler(max_retry_count=2)` (sur HTTP 429 il attend la valeur de `Retry-After` plus une fraction de seconde, puis recommence) et `AsyncConnectionErrorRetryHandler(max_retry_count=2)`. Chaque appel est en plus borné à 8 s au total, reprises comprises (le cœur donne 10 s à `register_call`) : un `Retry-After` trop long donne donc `timeout` plutôt qu'une attente longue. Les tests vérifient les deux gestionnaires contre un faux serveur Slack en boucle locale (429 avec `Retry-After: 0`, réussite à la troisième tentative ; 429 permanent : 3 requêtes exactement ; `Retry-After: 30` : échec en moins d'une seconde).

## Recherche d'utilisateurs

`GET /v1/channels/{channel}/users?q=&limit=` (`searchChannelUsers`, tag `channels`, jeton Bearer) : `q` de 1 à 64 caractères, `limit` de 1 à 25 (10 par défaut). Réponse `[{id, displayName, avatarUrl}]` ; jamais d'adresse e-mail. Canal inconnu : `422 unknown_channel`.

Annuaire : `users.list` par pages de 200, au plus 25 pages et 5000 membres, un seul rafraîchissement à la fois par processus (verrou `asyncio.Lock`), cache de 5 minutes ; si un rafraîchissement échoue, l'annuaire périmé est servi. Sont exclus : comptes supprimés, bots, utilisateurs d'application, Slackbot. La recherche ignore la casse sur `name`, `real_name`, `display_name` et la partie locale de l'e-mail (présente seulement avec la portée `users:read.email`, que le manifest ne demande pas : sans elle ce critère est simplement absent). Les préfixes passent avant les correspondances au milieu du mot, puis tri alphabétique. Nom affiché : `display_name`, sinon `real_name`, sinon `name`. Avatar : `image_72` en priorité.

## Portées du manifest

Inchangé. `calls:write` (calls.add, calls.end, participants), `calls:read` (calls.info, non utilisé par l'adaptateur mais déjà dans le manifest du spike), `chat:write` (chat.postMessage), `im:write` (conversations.open), `users:read` (users.list), `commands` (T-041), `connections:write` côté jeton d'application. Aucune portée ajoutée.

## Ce qui n'est PAS vérifié sans un vrai espace de travail

Aucun test n'appelle Slack : tout repose sur des faux clients et des charges utiles tirées de la documentation. Restent à confirmer (ticket T-043, scénarios A, B, C, et réponses du spike T-012) :

1. Que `calls.add` avec un jeton bot et `created_by` = la personne appelée est accepté, et si l'invité qui est aussi le créateur reçoit une notification (Q3) ou peut refuser (Q5).
2. Que `chat.postMessage` avec le bloc `call` fonctionne dans un DM ouvert par `conversations.open` (Q4). La page de référence du bloc `call` n'a pas pu être lue (404) ; le format vient du guide Calls API et du modèle du SDK.
3. Les codes d'erreur réels de `calls.add` pour un jeton bot refusé : on suppose `not_allowed_token_type` ou `invalid_created_by`, mais Slack peut en renvoyer un autre ; tout code inconnu est traité comme un échec, pas comme un repli.
4. Si `title` est affiché comme du mrkdwn (on neutralise `<` et `>` par prudence) ou comme du texte brut.
5. `calls.participants.add` pour un participant déjà inscrit : la page documente `ok: true` avec `error: bad_users` et par ailleurs un échec ; les deux cas sont traités comme un succès.
6. `calls.end` sur un appel déjà terminé (`inactive_call`) et l'effet réel de `duration` dans la carte.
7. Les reconnexions du Socket Mode sur plusieurs heures (rafraîchissement de connexion), le comportement de `connect_async` avec un jeton d'application invalide en conditions réelles, et le mode HTTP de bout en bout.
8. Le débit réel de `users.list` sur un grand espace de travail (le plafond de 5000 membres s'applique).
9. Que l'événement `call_rejected` arrive en Socket Mode (Q5) : non abonné ici, voir T-041.

## Sources consultées (2026-11-30)

- Guide Calls API : <https://docs.slack.dev/apis/web-api/using-the-calls-api/>
- <https://docs.slack.dev/reference/methods/calls.add> (jeton bot : `created_by` obligatoire ; niveau 3)
- <https://docs.slack.dev/reference/methods/calls.end> (`duration` en secondes)
- <https://docs.slack.dev/reference/methods/calls.participants.add>
- <https://docs.slack.dev/reference/methods/calls.participants.remove>
- <https://docs.slack.dev/reference/methods/conversations.open> (`im:write`, niveau 3)
- <https://docs.slack.dev/reference/methods/chat.postMessage> (codes d'erreur, 1 message par seconde par canal)
- <https://docs.slack.dev/reference/methods/users.list> (niveau 2, `limit` conseillé de 200 au plus, curseur `response_metadata.next_cursor`, e-mail seulement avec `users:read.email`)
- <https://docs.slack.dev/reference/methods/users.info>
- <https://docs.slack.dev/reference/methods/auth.test>
- Socket Mode : <https://docs.slack.dev/apis/events-api/using-socket-mode> (jusqu'à 10 connexions, rafraîchissement régulier, acquittement par `envelope_id`) et Bolt Python : <https://docs.slack.dev/tools/bolt-python/concepts/socket-mode>
- Limites de débit : <https://docs.slack.dev/apis/web-api/rate-limits> (niveaux, 429 et `Retry-After`)
- SDK Python, reprises : <https://docs.slack.dev/tools/python-slack-sdk/web>
- Bloc `call` : la page dédiée <https://docs.slack.dev/reference/block-kit/blocks/call-block> renvoie 404 ; le format vient du guide Calls API ci-dessus.
- Versions installées lues dans `backend/.venv` : `slack-sdk` 3.48.0, `slack-bolt` 1.30.0 (signatures de `AsyncWebClient.calls_*`, `AsyncApp(client=...)`, `AsyncSocketModeHandler(app, app_token)` avec `connect_async`, `close_async` et `client.is_connected()`, `AsyncRateLimitErrorRetryHandler`, `AsyncConnectionErrorRetryHandler`, `AsyncSlackRequestHandler`).
