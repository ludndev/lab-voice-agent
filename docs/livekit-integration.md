# Intégration LiveKit : room, dispatch, token de join, minuteur `missed`, balayage au démarrage

Ce document décrit `voicelab.core.services.livekit` et `voicelab.core.services.lifecycle` (ticket T-039). Les routes HTTP qui appellent ces fonctions (T-031) sont décrites dans [calls-api.md](calls-api.md). Les règles générales sont dans [architecture.md](architecture.md), le service d'appels dans [calls-service.md](calls-service.md).

## Client serveur LiveKit

`LiveKitClient` est un `Protocol` minimal (`create_room`, `delete_room`, `list_room_names`, `create_dispatch`, `aclose`). `RealLiveKitClient` l'implémente avec `livekit.api.LiveKitAPI` (paquet `livekit-api` 1.2.x, épinglé dans `uv.lock`) :

- une seule session `aiohttp` partagée, créée au premier appel (dans la boucle en cours) et fermée par `aclose()` à l'arrêt de l'API ; délai de 10 s par requête ; `failover=False` (serveur auto-hébergé, pas de bascule de région LiveKit Cloud) ;
- les erreurs de la bibliothèque (`TwirpError`, erreurs `aiohttp`, délai dépassé) deviennent `LiveKitError(operation, code, status)` ; HTTP 404 ou code `not_found` devient `LiveKitNotFound`. Le message du serveur n'est jamais recopié : seul le code figure dans l'erreur, donc rien de secret dans les logs ni dans les événements.

Les tests utilisent un faux client (le `Protocol`) et, pour le vrai client, un petit serveur Twirp local (`aiohttp`) qui vérifie les requêtes protobuf, le chemin et les droits du JWT d'authentification. Aucun réseau.

## `LiveKitRoomManager` (implémente `RoomManager` de T-030)

- `create_room(room_name)` : `empty_timeout=120` s (ne s'applique qu'à une room VIDE ; or l'agent est dispatché dès la création et rejoint tout de suite, donc ce n'est PAS un filet de sécurité pour une room dont l'appel est terminé : voir la réconciliation du balayage et la note de T-033), `departure_timeout=10` s (la room se ferme 10 s après le départ du dernier participant, build brief section 6), `max_participants=1` : LiveKit ne compte **pas** les participants de type agent (vérifié sur le serveur v1.13.11), donc 1 admet l'agent plus UNE identité humaine ; une reconnexion avec la même identité passe, une troisième identité est refusée (avec 2, une troisième identité entrait). Échec : `RoomFailed` avec le code seulement.
- `delete_room(room_name)` : idempotent, une room absente (404) n'est pas une erreur. Les autres échecs lèvent `RoomFailed`.
- `dispatch_agent(room_name, call_id)` : dispatch **explicite** de l'agent `voice-agent` (`AGENT_NAME`) avec des métadonnées JSON, voir ci-dessous. Pas de dispatch automatique : le worker doit s'enregistrer avec `agent_name="voice-agent"` (T-033).
- `existing_rooms(names)` : noms qui existent encore (`list_rooms`), ou `None` si LiveKit est injoignable (utilisé par le balayage).
- `aclose()` ferme le client.

### Métadonnées du dispatch

Construites **à chaque appel** en relisant le profil de l'agent et la configuration des providers (jamais de cache), donc une modification de l'admin s'applique à l'appel suivant :

```json
{
  "version": 1,
  "call_id": "...",
  "reason": "texte nettoyé ou null",
  "language": "fr",
  "agent": {"system_prompt": "...", "greeting": "...", "max_duration_s": 600, "tools": ["end_call", "get_current_time"]},
  "providers": { "version": 1, "language": "fr", "llm": {...}, "stt": {...}, "tts": {...} }
}
```

`providers` est `ResolvedProviderSet.to_dispatch_metadata()` : `preset`, `base_url`, `model`, `voice`, `has_key`, jamais une clé. Les clés d'API viennent de l'environnement du worker. La clé de join, le `join_url`, le secret LiveKit et les clés de modèles n'y figurent jamais (test dédié sur le JSON envoyé).

Garde-fous :

- `ResolvedProviderSet.problems()` est appelé ici : un jeu non constructible (URL ou modèle manquant, préréglage local avec une URL d'environnement distante) est refusé avec `DispatchFailed` (code `dispatch_failed`, message = liste des problèmes, sans valeur ni clé). Aucun dispatch n'est envoyé à LiveKit. Le contrôle a lieu au dispatch, donc après `create_room` : `CallService.start_call` marque alors l'appel `failed` (événement `call.failed`, `stage: dispatch`, distinct de `stage: room`), supprime la room et lève `RoomFailed`. Un appel qui n'est plus `ringing` ni `active` n'est jamais dispatché (`DispatchFailed("call is not live")`).
- Taille : le champ `metadata` est « une chaîne limitée à 512 KiB » (doc LiveKit). Au-delà, `DispatchFailed("dispatch metadata exceeds the LiveKit size limit")` : on refuse plutôt que de tronquer (un JSON coupé est illisible pour l'agent).
- Appel ou profil introuvable : `DispatchFailed` avec une raison fixe.

## Token de join

`mint_join_token(settings, call, now, *, name=None, ttl=5 min) -> JoinToken(token, identity, room_name, expires_at)`.

| Élément | Valeur | Raison |
| --- | --- | --- |
| identité (`sub`) | `user-<call_id>` | identifiant opaque (ULID), sans donnée personnelle (LiveKit journalise les identités) ; stable par appel : une reconnexion remplace l'ancienne connexion |
| `room_join` + `room` | la room de cet appel seulement | un token ne sert qu'à un appel |
| `can_subscribe` | oui | entendre l'agent, lire les sous-titres |
| `can_publish` | oui, `can_publish_sources=["microphone"]` | seul le micro peut être publié (ni caméra, ni partage d'écran) |
| `can_publish_data` | **non** | les sous-titres sont publiés par l'agent (flux de transcription) ; le navigateur n'a qu'à les lire. À revoir seulement si la page `/join` (T-038) doit envoyer des données |
| autres droits | aucun | pas de `room_create`, `room_admin`, `room_list`, `hidden`, `agent`... |
| TTL | 5 minutes (`JOIN_TOKEN_TTL`, paramètre `ttl`) | la doc : l'expiration ne concerne que la connexion initiale, les reconnexions utilisent les tokens renouvelés par le serveur |

Le JWT est signé avec `LIVEKIT_API_KEY` et `LIVEKIT_API_SECRET`. Le secret n'est jamais journalisé. `now` date `expires_at` ; les claims `nbf` et `exp` sont posés par la bibliothèque avec l'horloge système. Le test décode le token avec `TokenVerifier` de la version épinglée.

## `CallLifecycle` : effets de bord des états terminaux

`CallLifecycle(session_factory, channels, rooms, *, clock, sleep, missed_delay_s=60)`.

- `finish_call(call_id, to, *, event_type, payload, background=False)` : transition atomique vers `missed`, `rejected`, `failed` ou `completed` (via `calls.transition`, `idempotent=True`), puis `run_side_effects`. Renvoie `True` si **cet appelant** a gagné la transition, `False` si un autre acteur a déjà fait évoluer l'appel : le perdant ne fait rien de plus (pas de double `end_call`). Seul `CallNotFound` peut remonter.
- `background=True` : la transition est validée au retour, les effets de bord tournent comme tâches suivies (`spawn_side_effects`, 8 en parallèle au plus, attendues par `drain()` et bornées par `shutdown()` ; `drain()` n'attend que les tâches non terminées, cède la main à chaque tour et est borné à 30 s : l'ancienne boucle `while self._background: gather(...)` tournait à 100 % de CPU sans jamais céder quand une tâche terminée n'avait pas encore été retirée). **Les chemins de requête (raccrocher, refuser, échec) et le balayage doivent l'utiliser** : un LiveKit ou un canal lent ne doit pas bloquer la réponse HTTP.
- `run_side_effects(call_id)` : sur un appel terminal, supprime la room (idempotent) puis, **seulement si `channel_call_id` n'est pas `None`**, appelle `Channel.end_call(channel_call_id, duration_s)`. Chaque étape est au mieux, avec un délai de 10 s : une erreur est journalisée (nom de la classe seulement) et enregistrée comme `CallEvent` (`room.delete_failed`, `channel.end_failed`, charge `{"error": "<Classe>"}`), jamais levée vers l'appelant. Si le canal est inconnu, c'est la même chose.
- Scénario C (build brief section 11) : aucun join pendant 60 s, puis refus. Le minuteur passe l'appel `missed` (room supprimée, appel terminé côté canal) ; le refus tardif (`mark_rejected`) ne trouve plus d'appel `ringing` et ne fait rien : ni room ouverte, ni appel orphelin côté canal.

### Minuteur `missed`

- `schedule_missed_timer(call_id, delay=None)` (60 s par défaut) : tâche `asyncio` enregistrée dans un registre en mémoire ; en reprogrammer une remplace la précédente. `sleep` et `clock` sont injectables pour les tests.
- `cancel_timer(call_id)` : à appeler quand l'appel devient `active` (T-031, webhook `participant_joined`) ; `finish_call` l'annule aussi pour tout état terminal.
- À l'expiration : `finish_call(..., MISSED)`. Course avec un join à 59,9 s : les deux acteurs font un compare-and-set `ringing -> ...` ; la base désigne un seul gagnant, le perdant ne fait rien (50 itérations dans les tests). Un `participant_joined` qui perd contre le minuteur est ignoré (`mark_active` renvoie `False`, réponse 200 du webhook).
- Un minuteur qui a fini son attente sort du registre avant sa transition : `cancel_timer` ne l'interrompt plus (il renvoie `False`), la transition se règle par le compare-and-set.
- `shutdown()` : annule les minuteurs en attente, laisse finir les transitions déjà commencées, laisse 2 s aux effets de bord en arrière-plan puis les annule, refuse les nouveaux minuteurs. Appelé à l'arrêt de l'API. L'appel est déjà terminal en base. Une room dont la suppression a été annulée, ignorée après `shutdown()` ou en échec (`room.delete_failed`) reste ouverte tant que l'agent y est (`empty_timeout` ne concerne que les rooms vides) : c'est la réconciliation du prochain balayage qui la supprime, et l'agent doit quitter la room (T-033).

## Balayage au démarrage

`sweep_stale_calls(session_factory, lifecycle, now, *, rooms=None, limit=200)`, lancé par le lifespan de l'API après les migrations **comme tâche d'arrière-plan** (`app.state.sweep_task`, non attendue : le démarrage n'attend pas LiveKit ; délai de 30 s pour sa phase base de données ; une erreur est journalisée, jamais fatale). Ordre : d'abord toutes les transitions en base et la reprogrammation des minuteurs (rapide, sans réseau), puis les effets de bord (suppression des rooms, fin d'appel côté canal) en tâches de fond bornées. Un LiveKit bloqué ne laisse donc aucun appel périmé en `ringing`. Le contrôle des rooms (`list_rooms`) a un délai de 5 s ; au-delà il est traité comme « LiveKit injoignable ». Les minuteurs sont en mémoire et donc perdus au redémarrage.

| Cas | Action |
| --- | --- |
| `ringing` depuis au moins 60 s | `missed` + effets de bord |
| `ringing` depuis moins de 60 s | minuteur reprogrammé pour le temps restant |
| `active` depuis plus de `max_duration_s` + 60 s (valeur **actuelle** du profil, relue au balayage, pas celle en vigueur au début de l'appel) | `failed`, événement `call.failed` (`stage: sweep`, `reason: max_duration_exceeded`) |
| `active` dont la room n'existe plus (`list_rooms`) et active depuis au moins 30 s | `failed` (`reason: room_gone`) |
| LiveKit injoignable | le contrôle des rooms est ignoré (aucune hypothèse), le reste du balayage a lieu |

**Réconciliation des rooms orphelines** (au mieux, après les transitions) : liste des rooms `call-*` (la liste est lue AVANT la base : `start_call` valide la ligne `Call` avant de créer la room, donc une room listée a toujours sa ligne), suppression en arrière-plan de celles dont l'appel est terminal ou inconnu. Jamais touchées : rooms d'appels `ringing` ou `active`, rooms dont le nom ne commence pas par `call-`. LiveKit injoignable ou plus de 5 s : rien n'est fait. Au plus `limit` rooms par passage (l'API de liste n'a pas de pagination). Le préfixe `call-` suppose que ce projet LiveKit ne sert pas d'autres applications.

**Une seule passe par démarrage.** Le balayage ne tourne qu'au démarrage de l'API : ce qui dépasse le lot de 200 lignes, le délai de 30 s ou le délai de grâce `room_gone` est revu au redémarrage suivant. Un balayage périodique (toutes les quelques minutes) est un point de backlog.

Idempotent (un second passage ne trouve plus rien) et sûr avec deux workers : chaque appel passe par le compare-and-set, un seul balayeur gagne et déclenche les effets de bord. Au plus `limit` appels de chaque sorte par passage, les plus anciens d'abord.

## Câblage

Le lifespan de `create_app` construit `LiveKitRoomManager` (client réel, créé paresseusement), un `ChannelRegistry` (canal `web` hors production) s'il n'y en a pas, et `CallLifecycle` ; ils sont dans `app.state.rooms`, `app.state.channels` et `app.state.lifecycle`. `create_app` lui-même ne fait rien de tout cela : l'export OpenAPI et les tests qui ne démarrent pas le lifespan n'ont besoin ni de réseau ni de base. Le lifespan instancie aussi `CallService(session_factory, channels, settings, rooms=rooms, lifecycle=lifecycle)` dans `app.state.calls` (T-031). `create_app` pose `app.state.clock` (horloge injectable) et `app.state.join_limits` (limites de débit du join).

## Câblage (T-031, fait)

- `POST /v1/calls` appelle `lifecycle.schedule_missed_timer(call_id)` juste après `CallService.start_call`, puis poste la carte.
- Le webhook `participant_joined` appelle `CallLifecycle.mark_active` (annule le minuteur puis `ringing -> active`, un seul gagnant) ; `Channel.add_participant` part en tâche de fond (`spawn_participant_add`).
- Hangup, `participant_left`, `room_finished` et les échecs passent par `finish_call(..., background=True)`. `participant_left` ajoute `remove_participant=True` : `Channel.remove_participant` précède `Channel.end_call` dans la même tâche de fond.
- UN SEUL code 410 public pour le join : `join_gone`. `join_key_invalid`, `join_key_expired`, `join_key_used` restent dans les journaux (sans la clé).
- L'adaptateur Slack (T-040) fournit l'échappement mrkdwn (`escape_mrkdwn`, utilisé par `notify`) ; son usage pour le motif dans la réponse du `/callme` et l'allowlist par défaut de l'installeur restent à T-041.
- Fait (T-033) : l'agent passe `reason` comme donnée utilisateur citée et délimitée, jamais dans le prompt système ; il valide les métadonnées de façon stricte, quitte la room sans arrivée de l'humain sous 60 s, 10 s après le départ du dernier humain et à `max_duration_s` (en supprimant la room, ce qui fait envoyer les webhooks de fin). Voir [agent-worker.md](agent-worker.md).
- Fait (T-031) : ces webhooks sont reçus et finalisent l'appel (`api/webhooks.py`) : `participant_left` de l'identité utilisateur (y compris avec `disconnect_reason` `ROOM_DELETED`) passe l'appel `completed`, `room_finished` passe un appel `active` en `completed` et un appel `ringing` en `missed`.
- URL du webhook pour `deploy/livekit.yaml` (câblée en T-037) : voir [calls-api.md](calls-api.md), section « Webhook LiveKit ».

## `room.auto_create: false`

`deploy/livekit.yaml` désactive la création automatique de rooms : toutes les rooms sont créées explicitement par l'API (`create_room`). Clé vérifiée dans `config-sample.yaml` de LiveKit v1.13.11 (`room.auto_create`). Conséquence : le test manuel du spike (`scripts/dev_token.py`) échouerait en 404 sur une room inexistante ; ajouter `--create-room` (crée la room par l'API, avec les mêmes options, de façon idempotente) : `uv --directory backend run python ../scripts/dev_token.py spike-room alice --create-room` (adresse du serveur : `--api-url` ou `LIVEKIT_API_URL`, `ws://localhost:7880` par défaut ; le `LIVEKIT_URL` de `.env` est l'adresse interne de Docker). Vérifié sur un vrai serveur v1.13.11 : rejoindre une room inexistante donne 404, et un dispatch vers une room inexistante échoue.

## Test contre un vrai serveur

`tests/test_livekit_server.py` est ignoré sauf si `LIVEKIT_TEST_URL` (avec `LIVEKIT_TEST_API_KEY` et `LIVEKIT_TEST_API_SECRET`) est défini : création, liste, dispatch et suppression d'une room. Il passe contre le serveur épinglé (`livekit/livekit-server:v1.13.11`, vérifié en revue avec un vrai serveur : correspondance 404, limite de 512 KiB, droit micro seul, comptage des participants agent). Le job Docker de la CI démarre LiveKit via `deploy/docker-compose.yml` mais n'exécute pas ce test.

## Sources consultées

- Dispatch explicite, `agent_name`, métadonnées (limite de 512 KiB) : https://docs.livekit.io/agents/server/agent-dispatch/
- Tokens d'accès, TTL, `VideoGrants` (`roomJoin`, `canPublish`, `canPublishData`, `canSubscribe`, `canPublishSources`), identité : https://docs.livekit.io/frontends/authentication/tokens/
- Rooms (`empty_timeout`, `max_participants`, suppression) : https://docs.livekit.io/intro/basics/rooms-participants-tracks/rooms/
- Vue d'ensemble de LiveKit Agents : https://docs.livekit.io/agents/
- API du paquet installé `livekit-api` 1.2.3 (`LiveKitAPI`, `RoomService`, `AgentDispatchService`, `AccessToken`, `VideoGrants`, `TokenVerifier`, `WebhookReceiver`, `TwirpError`) : lue dans `backend/.venv/lib/python3.12/site-packages/livekit/api/`. `departure_timeout` est un champ de `CreateRoomRequest` (`livekit.protocol.room`).
- Webhooks LiveKit (route et vérification de signature : T-031, détails dans [calls-api.md](calls-api.md)) : https://docs.livekit.io/home/server/webhooks/
- Côté worker (lecture du dispatch, métadonnées de job, `agent_name`) : [agent-worker.md](agent-worker.md), qui liste les pages relues pour T-033.
