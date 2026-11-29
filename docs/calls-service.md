# Service d'appels : machine à états, clés de join, registre des canaux

Ce document décrit `voicelab.core.services.calls`, `voicelab.core.channels`, `voicelab.core.errors` et le canal de développement `voicelab.channels.web` (ticket T-030). Les routes HTTP (T-031) sont dans [calls-api.md](calls-api.md) ; l'intégration LiveKit (T-039) est dans [livekit-integration.md](livekit-integration.md). Les règles générales sont dans [architecture.md](architecture.md).

## Règles de transaction

Les fonctions qui reçoivent une `AsyncSession` (`transition`, `issue_join_key`, `consume_join_key`) ne font jamais de `commit` : l'appelant possède la transaction (`async with factory() as s, s.begin():`). Elles lèvent une erreur de domaine sans rien écrire en cas d'échec.

Les instructions compare-and-set doivent être la **première** instruction de leur transaction : sur SQLite, lire puis écrire peut échouer tout de suite en `SQLITE_BUSY_SNAPSHOT` (que `busy_timeout` ne rejoue pas), alors qu'un `UPDATE` initial attend le verrou d'écriture. Sur Postgres, le niveau d'isolation doit rester `READ COMMITTED` (valeur par défaut) : sous `REPEATABLE READ`, le perdant de la course recevrait une erreur de sérialisation au lieu de zéro ligne modifiée.

## Machine à états

`ALLOWED_TRANSITIONS` reproduit exactement le tableau d'[architecture.md](architecture.md) : `ringing` vers `active`, `missed`, `rejected` ou `failed` ; `active` vers `completed` ou `failed` ; aucun départ depuis un état terminal.

`transition(session, call_id, to, *, event_type, payload, now, idempotent=False)` :

- Compare-and-set atomique : `UPDATE call SET status=:to ... WHERE id=:id AND status IN (:états_autorisés) RETURNING id`. Quand deux transitions se disputent un appel, la base sérialise l'écriture de la ligne ; la perdante ne trouve aucune ligne et reçoit `InvalidTransition`. Un seul gagnant, sans verrou applicatif.
- `active` renseigne `started_at`. Un état terminal renseigne `ended_at` et `duration_s` (secondes entières depuis `started_at`, **0** si l'appel n'a jamais démarré) et fait expirer les clés de join non utilisées de l'appel.
- Un `CallEvent` est écrit dans la même transaction (la charge utile reçoit `status`, et `duration_s` pour un état terminal). Ne mettre aucun secret ni URL de join dans `payload`.
- Retourne `True` si appliquée. `idempotent=True` : un appel déjà dans l'état demandé renvoie `False` sans rien écrire (utile aux rejeux de webhooks ou de boutons) ; toute autre transition illégale lève quand même `InvalidTransition`. Par défaut, rejouer une transition est une erreur : l'appelant choisit.
- `CallNotFound` si l'identifiant est inconnu.

## Clés de join

- `issue_join_key(session, call_id, *, now, ttl=5 min)` renvoie `secrets.token_urlsafe(32)` (256 bits d'entropie). Seul le **hash SHA-256 en hexadécimal** est stocké (`join_key.key_hash`) : avec 256 bits aléatoires, un hash simple suffit (pas de sel ni de fonction lente). La clé en clair n'existe que dans la valeur de retour.
- `consume_join_key(session, call_id, key, *, now)` est atomique et à usage unique : un seul `UPDATE join_key SET used_at=:now WHERE key_hash=:h AND call_id=:id AND used_at IS NULL AND expires_at > :now AND` l'appel est `ringing` ou `active`. Parmi N tentatives simultanées, une seule réussit. En cas d'échec, la ligne est relue uniquement pour classer l'erreur :

| Exception | `code` | Cas |
| --- | --- | --- |
| `JoinKeyInvalid` | `join_key_invalid` | clé inconnue, mal formée (vide, plus de 512 caractères) ou appartenant à un autre appel |
| `JoinKeyUsed` | `join_key_used` | clé déjà consommée |
| `JoinKeyExpired` | `join_key_expired` | `now >= expires_at` (à l'instant exact, la clé est expirée), ou appel déjà terminal |

  L'API (T-031) les traduit toutes en un seul HTTP 410 `join_gone` (scénario G du brief) ; ces trois codes restent dans les journaux. Le message ne révèle rien de plus que le code. Le numéro d'appel est comparé en temps constant (`hmac.compare_digest`) ; la clé elle-même n'est comparée que par la base, via son hash unique.
- Une clé meurt avec l'appel : passer en état terminal avance `expires_at` des clés non utilisées à l'instant de la transition, et `consume_join_key` refuse aussi tout appel terminal (même si l'horloge injectée est antérieure).
- Horloge injectable : `now` est un paramètre ; `CallService` reçoit un `clock: Callable[[], datetime]` (par défaut `utcnow`, UTC avec fuseau, comme `UTCDateTime` l'exige).

## `CallService` (implémente `CallsPort`)

`CallService(session_factory, channels, settings, *, rooms=None, clock=utcnow)`.

`start_call(channel, user_id, conversation_id, reason)` :

1. Canal inconnu : `UnknownChannel`. Utilisateur non autorisé (ou identifiant vide ou de plus de 64 caractères) : `UserNotAllowed`.
2. Première transaction : `Call` en `ringing` (id ULID, `room_name = call-<id>`), clé de join, événement `call.created` (sans clé ni `join_url`).
3. `RoomManager.create_room` puis `dispatch_agent`. Par défaut `NoopRoomManager` ; T-039 fournit l'implémentation LiveKit (`LiveKitRoomManager`) ; `CallLifecycle` porte la suppression de la room et la fin de l'appel côté canal. Une erreur marque l'appel `failed` (événement `call.failed`, `stage: room`) et lève `RoomFailed`.
4. `join_url = <PUBLIC_BASE_URL>/join/?id=<id>&k=<clé>` (paramètres encodés par `urlencode`), puis `Channel.register_call` (une seule tentative, délai de 10 s : les nouvelles tentatives sont l'affaire de l'adaptateur). Échec ou délai dépassé : l'appel passe `failed` (événement `call.failed`, `stage: register_call`, seul le **nom** de la classe d'exception est enregistré), la room est supprimée au mieux, et `ChannelFailed` est levée.
5. Seconde transaction : `channel_call_id` est enregistré (`None` accepté : mode bouton de secours, événement `channel.fallback_mode`, sinon `channel.registered`).
6. Retourne `StartedCall`. La carte n'est pas postée ici : c'est le rôle de l'appelant.

Le `join_url` n'est jamais journalisé ni stocké ; les logs ne contiennent que `call_id`, le canal et le statut. L'annulation de la tâche pendant `register_call` laisse l'appel en `ringing` : le balayage de démarrage (T-039) le ramasse.

`reason` est nettoyé : caractères de contrôle et de format remplacés par des espaces, espaces fusionnés, 200 caractères au plus, `None` si vide.

`mark_rejected(channel_call_id, user_id)` : `ringing` vers `rejected` (événement `call.rejected`), puis suppression de la room au mieux. Idempotent : identifiant inconnu, appel déjà terminal ou plus en `ringing` = rien. Un `user_id` qui n'est pas le destinataire de l'appel est ignoré (journal d'avertissement). Comme `channel_call_id` n'est pas unique en base (F-005), on prend l'appel `ringing` le plus récent.

`is_user_allowed(channel, user_id)` : `slack` seulement pour les identifiants de `SLACK_ALLOWED_USER_IDS` (**liste vide = personne**) ; `web` autorisé hors production ; tout autre canal refusé.

## Registre des canaux et canal `web`

`ChannelRegistry(app_env)` : `register`, `get`, `names`, `in`. Un nom inconnu lève `UnknownChannel` ; un doublon lève `ValueError` (erreur de programmation). Le canal `web` est refusé quand `app_env == "prod"` (`UnknownChannel`). `voicelab.channels.web.register_web_channel(registry)` ne l'enregistre que hors production et renvoie un booléen ; `core` n'importe aucun adaptateur, c'est le démarrage de l'API qui assemble le registre.

`WebChannel` est un adaptateur sans effet : `register_call` renvoie `web-<call_id>`, `post_call_card`, `notify`, `add_participant`, `remove_participant`, `end_call` ne font rien, `search_users` renvoie un utilisateur fixe (`web-dev-user`).

## Erreurs de domaine

`voicelab.core.errors` (aucun import FastAPI) : chaque exception porte un `code` stable, au même format que `api.errors.ErrorCode`. `api/errors.py` (`DOMAIN_PROBLEMS`) les convertit en problèmes HTTP (voir [calls-api.md](calls-api.md)).

| Exception | `code` |
| --- | --- |
| `InvalidTransition` | `invalid_transition` |
| `JoinKeyInvalid`, `JoinKeyExpired`, `JoinKeyUsed` | `join_key_invalid`, `join_key_expired`, `join_key_used` |
| `UnknownChannel` | `unknown_channel` |
| `UserNotAllowed` | `user_not_allowed` |
| `ChannelFailed` | `channel_failed` |
| `CallNotFound` (ajout) | `call_not_found` |
| `RoomFailed` (ajout) | `room_failed` |
| `DispatchFailed` (T-039) | `dispatch_failed` |

## Tests

`backend/tests/test_calls_service.py` (SQLite temporaire, hors ligne) : les 36 couples (de, vers), 50 transitions concurrentes (un seul gagnant), 50 `consume_join_key` parallèles (un succès, 49 `JoinKeyUsed`), expiration aux bornes, absence de la clé dans le fichier SQLite (WAL compris), les logs et les événements, mauvais appel, clé morte avec l'appel, durées, filtrage du canal `web` en production, registre, nettoyage de `reason`, `start_call` avec `channel_call_id` nul ou canal en échec, liste d'autorisation.

Test de compatibilité Postgres, facultatif : `TEST_POSTGRES_URL=postgresql+asyncpg://... uv run pytest tests/test_calls_service.py -k postgres` (il recrée les tables de cette base : à ne pas pointer sur une base utile). Il a été exécuté contre Postgres 16 en local (3 passages) ; la CI n'a pas de Postgres, il est donc ignoré par défaut.

## Sources

- Python `secrets` : https://docs.python.org/3/library/secrets.html
- Python `hashlib` : https://docs.python.org/3/library/hashlib.html
- Python `hmac.compare_digest` : https://docs.python.org/3/library/hmac.html#hmac.compare_digest
- Python `asyncio.timeout` : https://docs.python.org/3/library/asyncio-task.html#asyncio.timeout
- SQLAlchemy 2.1, `update()` et `returning()` : https://docs.sqlalchemy.org/en/21/tutorial/data_update.html
- SQLAlchemy 2.1, SQLite et aiosqlite (isolation, transactions) : https://docs.sqlalchemy.org/en/21/dialects/sqlite.html
- Postgres, niveaux d'isolation (`READ COMMITTED` ré-évalue le `WHERE` après l'attente d'un verrou de ligne) : https://www.postgresql.org/docs/16/transaction-iso.html
- SQLite `RETURNING` : https://www.sqlite.org/lang_returning.html
- SQLite WAL et `BUSY_SNAPSHOT` : https://www.sqlite.org/wal.html
- Horloge : `datetime.now(UTC)` injectable via un paramètre `now` ou `clock` (voir `models.utcnow`).
