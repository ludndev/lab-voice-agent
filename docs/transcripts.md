# Transcriptions, latences par tour et rétention

Ticket T-034. Code : `backend/src/voicelab/agent/recorder.py` (lignes à écrire), `agent/persist.py` (écriture en base), `core/services/retention.py` (purge, côté API). Le contrat des événements de latence est lu par `core/services/call_metrics.py` (voir [calls-api.md](calls-api.md)).

## Flux de données

```text
AgentSession (LiveKit)                    worker.py (CallRunner)         recorder.py            persist.py              base partagée
conversation_item_added  ───────────────► _on_item_added ─► on_turn ─► lignes + événement ─► file ─► écrivain ─► transcript_turn
say(accueil, add_to_chat_ctx=False) ─────► callback de fin ─► on_turn(greeting=True)                  (lots)        call_event (turn.latency)
participant_connected (humain) ──────────► on_human_joined (origine de l'horloge)
arrêt du job (add_shutdown_callback) ────► on_closed + aclose(5 s) : vidage borné
```

- **Événements LiveKit utilisés** (livekit-agents 1.9.0 installé, lu dans `voice/events.py`, `voice/agent_activity.py`, `llm/chat_context.py`) : `conversation_item_added` (`ChatMessage` : texte, `role`, `interrupted`, `created_at`, `metrics`). Le message de l'utilisateur arrive quand le tour est validé ; celui de l'agent quand sa parole est terminée ou coupée (`interrupted=True`, texte = ce qui a été réellement prononcé). `metrics_collected` de la session est **déprécié** en 1.9 (la doc dit : latences par tour dans `ChatMessage.metrics`, usage dans `session_usage_updated`) : il n'est pas utilisé. `user_input_transcribed` (transcription partielle ou finale) et `speech_created` (pas de métriques) ne sont pas nécessaires : le tour validé suffit. `agent_state_changed` non plus.
- **Contenu de `ChatMessage.metrics`** (`MetricsReport`, seules les clés mesurées sont présentes) : message utilisateur : `transcription_delay` (fin de parole → transcription finale), `end_of_turn_delay` (fin de parole → décision de fin de tour), `on_user_turn_completed_delay` ; message agent : `llm_node_ttft` (premier token du LLM), `tts_node_ttfb` (premier octet audio du TTS), `playback_latency`, `e2e_latency` (fin de parole de l'utilisateur → début de la réponse), `llm_node_tps`, `started_speaking_at`, `stopped_speaking_at`. En mode texte (`session.run`) il n'y a ni STT ni TTS : seul `llm_node_ttft` existe (vérifié, voir les tests).
- **L'accueil dit avec un motif** utilise `add_to_chat_ctx=False` (le motif est une donnée utilisateur, jamais une parole du modèle, voir [agent-worker.md](agent-worker.md)) : LiveKit ne déclenche alors **pas** `conversation_item_added`. Le worker enregistre donc l'accueil lui-même, quand le `SpeechHandle` de `say` se termine, avec le texte prévu (rôle `agent`, `interrupted` vrai si l'utilisateur l'a coupé : dans ce cas le texte est l'accueil complet, pas la partie entendue). Sans motif, l'accueil passe par `conversation_item_added` comme tout message : pas d'enregistrement en double. L'accueil n'a pas d'événement de latence.
- Autres `say` du worker (avertissement de durée, au revoir) : `add_to_chat_ctx=True`, donc enregistrés par `conversation_item_added`.

## Lignes écrites

- `transcript_turn` : `role` (`user` ou `agent`), `text`, `at_ms`.
- `call_event` de type `turn.latency`, un par **réponse de l'agent générée par le modèle**, c'est-à-dire un message agent qui porte `llm_node_ttft` ou `tts_node_ttfb` (l'accueil sans motif, l'avertissement de durée maximale et l'au revoir de l'outil `end_call` n'ont aucune métrique du LLM : ils sont enregistrés comme tours de texte mais n'ont pas d'événement et ne comptent pas comme tour ; le tour d'index `n` = l'énoncé de l'utilisateur qui précède, s'il y en a un, et la réponse), charge utile exacte lue par `summarize_latency` :

  ```json
  {"turn": 3, "stt_ms": 180, "llm_first_token_ms": 420, "tts_first_byte_ms": 150, "interrupted": false}
  ```

  Entiers en millisecondes, `null` quand LiveKit n'a pas mesuré. `stt_ms` = `transcription_delay` du message utilisateur auquel la réponse répond ; `llm_first_token_ms` = `llm_node_ttft` ; `tts_first_byte_ms` = `tts_node_ttfb` ; `interrupted` = la réponse a été coupée. Un énoncé de l'utilisateur sans réponse (appel terminé, ou réponse annulée) produit son événement à la fermeture, avec seulement `stt_ms`. La durée de l'appel est déjà dans `Call.duration_s`. `end_of_turn_delay` n'est pas stocké (le contrat est figé : `getCall` ignore les champs inconnus mais le schéma documenté reste ce contrat).
- Les identifiants sont des ULID créés par l'agent, **croissants dans un appel** (ordre stable à l'intérieur d'une même milliseconde). Les insertions sont `ON CONFLICT (id) DO NOTHING` : un réessai après un échec ambigu ne duplique rien.

## Origine de l'horloge (`at_ms`)

`transcript_turn.at_ms` = millisecondes entre **l'arrivée de l'humain telle que l'agent la voit** (événement `participant_connected` de la room, première arrivée seulement ; à défaut, le démarrage de la session) et le **début** du message (`ChatMessage.created_at`, heure d'époque posée par LiveKit, antidatée au début de la parole pour l'utilisateur). Valeur jamais négative.

`Call.started_at` est posé par l'API au webhook `participant_joined` : l'agent ne le connaît pas exactement. L'écart est le délai du webhook, en général quelques dizaines à quelques centaines de millisecondes ; avec Postgres sur un autre hôte s'y ajoute le décalage d'horloge entre machines. Pour afficher une heure absolue, l'admin peut prendre `Call.started_at + at_ms` en sachant que l'erreur est inférieure à la seconde dans les cas normaux ; pour ordonner et mesurer des écarts, `at_ms` seul est exact. Les événements `turn.latency` ont `at` = heure d'époque de début de la réponse (horloge de l'agent).

## Limites (protection de la base et de l'affichage)

| Limite | Valeur | Effet |
| --- | --- | --- |
| Texte d'un tour | 8 Kio (UTF-8) | coupé à une frontière de caractère, marqueur ` [...]` |
| Tours par appel | 1000 | au-delà, plus rien n'est enregistré (un journal avec les compteurs, une fois) |
| Octets de texte par appel | 256 Kio | idem |
| Événements `turn.latency` par appel | 1000 | idem |
| File en mémoire | 2000 lignes | une file pleine abandonne la ligne et la compte |

`getCall` renvoie au plus 2000 tours et 2000 événements : les limites ci-dessus restent en dessous. Les caractères de contrôle (`Cc`), de format (`Cf` : zéro-largeur, inversion bidirectionnelle), les substituts, l'usage privé et les points non assignés sont retirés ; retours à la ligne et tabulations deviennent des espaces ; le texte est rogné. Un tour vide après nettoyage n'est pas enregistré.

## Écriture en base : ne jamais gêner l'appel

- Les méthodes de `TranscriptRecorder` sont synchrones, instantanées et ne lèvent jamais ; l'écriture se fait dans **une tâche** (`TranscriptWriter`) qui vide la file par lots de 50, avec le moteur asynchrone du projet (`core/db.py`, mêmes PRAGMA SQLite : WAL, clés étrangères, `busy_timeout` 5 s) et `DATABASE_URL` de l'environnement de l'agent. Le moteur est créé au premier envoi (aucun fichier créé tant qu'il n'y a rien à écrire).
- Une transaction en lecture seule vérifie d'abord les appels (existence, état) ; la transaction d'insertion commence par son écriture (SQLite ne sait pas promouvoir un instantané de lecture périmé en écriture : « database is locked » immédiat). Un appel inconnu, ou terminé depuis plus d'une heure, ne reçoit plus de lignes (comptées). Un appel qui vient de se terminer en reçoit encore : l'API le finalise avant que l'agent n'ait vidé sa file, c'est le cas normal. L'agent ne modifie **jamais** l'état d'un appel.
- **Erreurs** : une erreur de contrainte ou de données est abandonnée tout de suite ; toute autre erreur (base verrouillée, indisponible, **table absente parce que l'API n'a pas encore migré**, délai de 15 s dépassé) est réessayée avec une attente exponentielle de 0,5 s à 5 s, pendant 60 s au plus par lot, puis le lot est abandonné et compté (`dropped_failed`). Les erreurs d'un lot ne bloquent pas les suivants.
- **Fin d'appel** : l'agent supprime la room puis termine le job ; le callback d'arrêt (`add_shutdown_callback`, LiveKit les attend 10 s par défaut avant de tuer le processus, `shutdown_process_timeout`) émet les événements en attente et vide la file en **5 s au plus**, puis ferme le moteur (5 s au plus) : le tout est borné à **7 s** par le worker (`FLUSH_TIMEOUT_S + 2`), sous les 10 s de LiveKit ; ce qui n'est pas parti est compté (`dropped_shutdown`). Un arrêt brutal du processus (kill, panne) perd les lignes encore en mémoire.
- Journaux à l'arrêt : `transcript.flushed` avec les compteurs (`written`, `retries`, `dropped_*`), `transcript.rows_dropped` si besoin. Jamais de texte.

## Vie privée

Les transcriptions sont des **données personnelles**.

- Le texte est stocké tel quel (c'est le produit) après nettoyage et plafonnement, et **n'est jamais journalisé** : ni dans les journaux de l'agent, ni dans les métriques, ni dans les messages d'exception (les messages SQLAlchemy contiennent les paramètres de la requête, et en DEBUG les enregistreurs `aiosqlite`, `sqlalchemy.engine`, `sqlalchemy.pool` et `asyncpg` écrivent les requêtes `INSERT` avec le texte : `configure_agent_logging` les force à WARNING quel que soit le niveau racine ou `--log-level`, testé avec la racine en DEBUG ;  seuls les noms de classe et des compteurs sont écrits ; la tâche d'écriture attrape tout, donc aucune trace « Task exception was never retrieved »). Testé avec une chaîne distinctive et une base défaillante dont l'erreur la contient. Voir aussi le filtre `lk.pii.*` de [agent-worker.md](agent-worker.md).
- **Rétention** : `TRANSCRIPT_RETENTION_DAYS` (30 par défaut, 0 à 36500). Les tours des appels **terminés** (`completed`, `missed`, `rejected`, `failed`, avec `ended_at`) depuis plus de ce nombre de jours sont supprimés : au démarrage de l'API, puis toutes les heures (tâche lancée dans le `lifespan`, bornée à 120 s par passage, 200 lots de 500 par passage au plus, annulée à l'arrêt). Une erreur est journalisée (nom de classe) et la boucle continue. Les appels `ringing` ou `active` ne sont jamais touchés, même avec un `ended_at` ancien. **`0` = conserver sans limite** (pas de purge ; seule la suppression manuelle efface). La ligne de l'appel et ses événements restent ; un événement `transcript.purged` (`{"turns": n, "reason": "retention"}`, jamais de texte) est ajouté à chaque appel purgé.
- Plusieurs processus API : chaque lot est un seul `DELETE` avec sous-requête `LIMIT` (la transaction commence par son écriture : pas de promotion lecture vers écriture, qui échoue sur SQLite) ; les suppressions sont idempotentes (`RETURNING` : chaque ligne n'est comptée que par celui qui l'a supprimée). Sur SQLite un concurrent peut recevoir « database is locked » : la passe échoue, est journalisée, et la suivante termine.
- **Suppression manuelle** : `DELETE /v1/calls/{id}/transcript` ([calls-api.md](calls-api.md)). L'admin la proposera (T-051).
- Les métriques de latence ne contiennent aucun texte et ne sont pas purgées.

## Défaillances

| Situation | Effet sur l'appel | Effet sur les données |
| --- | --- | --- |
| Schéma absent (API pas encore migrée) | aucun | réessai 60 s, puis lot abandonné et compté |
| Base verrouillée ou indisponible | aucun (boucle audio jamais bloquée) | réessais bornés, puis abandon compté |
| Appel inconnu en base | aucun | lignes ignorées, comptées |
| File pleine (2000) | aucun | ligne abandonnée, comptée |
| Arrêt du job pendant l'écriture | aucun | vidage borné à 5 s, reste compté |
| Processus tué | aucun | lignes en mémoire perdues |
| Plafond par appel atteint | aucun | enregistrement arrêté, un journal de compteurs |

## Ce que T-037 (PR #26) doit fournir pour l'agent

Cette PR ne modifie pas `deploy/`. Le conteneur `agent` doit avoir :

1. le **volume nommé** `voicelab-data` monté au même chemin que dans `api` (par exemple `/data`), **en lecture et écriture** (WAL crée `-wal` et `-shm` à côté de la base) ; volume nommé local, un seul hôte (pas de NFS) : voir [architecture.md](architecture.md) ;
2. le **même utilisateur** (uid/gid) que `api` sur ce volume, sinon l'un ne peut pas ouvrir les fichiers WAL de l'autre ;
3. `DATABASE_URL` identique à celle de `api` (`sqlite+aiosqlite:////data/voicelab.db`, quatre barres pour un chemin absolu, ou Postgres) ;
4. `depends_on` n'est pas nécessaire : l'agent supporte de démarrer avant le schéma (réessais 60 s) ; l'ordre `api` d'abord reste conseillé.

## Affichage dans l'admin (T-051)

La page de détail d'un appel lit `GET /v1/calls/{id}` : `transcript` (rôle, texte, `at_ms`), `latency` (moyennes et une ligne par tour : STT, premier token LLM, premier octet TTS, interruption) et `events`. Le brief demande par appel : latence STT, premier token LLM, premier octet TTS, interruptions et durée. Une transcription purgée apparaît comme une liste vide avec l'événement `transcript.purged` ; les latences restent.

## À vérifier avec un vrai appel (non couvert hors ligne)

- Les valeurs réelles de `transcription_delay` (STT non streamé enveloppé par un `StreamAdapter`), `llm_node_ttft` et `tts_node_ttfb` avec les vrais fournisseurs ; hors ligne seules les formes sont vérifiées (mode texte et messages construits).
- Le comportement quand l'utilisateur coupe l'accueil (texte et drapeau).
- Le vidage au moment où l'agent supprime la room (délai total d'arrêt sous 10 s).
- SQLite WAL sur le vrai volume Docker avec deux conteneurs.

## Sources

- Sessions, événements (`conversation_item_added`, `user_input_transcribed`, `agent_state_changed`, `close`) : https://docs.livekit.io/agents/logic/sessions/
- Référence des événements (`conversation_item_added`, `speech_created`, dépréciation de `metrics_collected`, `session_usage_updated`) : https://docs.livekit.io/reference/agents/events.md
- Tours et interruptions : https://docs.livekit.io/agents/logic/turns/
- Job, `add_shutdown_callback`, `shutdown_process_timeout` : https://docs.livekit.io/agents/server/job/
- Source du paquet installé `livekit-agents` 1.9.0 : `voice/events.py` (`ConversationItemAddedEvent`, `SpeechCreatedEvent`, `MetricsCollectedEvent`), `llm/chat_context.py` (`ChatMessage.metrics`, `MetricsReport`), `voice/agent_activity.py` (où `_conversation_item_added` est émis, `add_to_chat_ctx`), `voice/speech_handle.py` (`add_done_callback`), `ipc/job_proc_lazy_main.py` (rappels d'arrêt exécutés en parallèle).
- SQLite WAL : https://www.sqlite.org/wal.html ; `INSERT ... ON CONFLICT` : https://www.sqlite.org/lang_upsert.html et https://www.postgresql.org/docs/16/sql-insert.html
