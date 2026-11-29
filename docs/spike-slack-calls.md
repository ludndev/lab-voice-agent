# Spike Phase 0 : Slack Calls API (go/no-go)

Objectif : savoir, sur un vrai workspace, si une carte d'appel s'affiche et si son bouton ouvre notre `join_url` (questions 1 et 2). Un NON sur Q1 ou Q2 arrête tout le projet (voir `.project/README.md`). Les réponses sont à remplir par toi (ticket T-012) ; ce document est livré avec les réponses vides.

Le code du spike : `scripts/slack_spike.py` (app Bolt asynchrone en Socket Mode, une seule connexion). Le manifest : `backend/src/voicelab/channels/slack/manifest.yaml`.

## 1. Créer l'app Slack depuis le manifest

1. Va sur <https://api.slack.com/apps> > **Create New App** > **From a manifest**, choisis ton workspace.
2. Colle le contenu de `backend/src/voicelab/channels/slack/manifest.yaml` (format YAML) et crée l'app.
3. **Install to Workspace** (menu *Install App*) : copie le **Bot User OAuth Token** (`xoxb-...`).
4. *Basic Information* > **App-Level Tokens** > **Generate Token and Scopes** avec la portée `connections:write` : copie le jeton (`xapp-...`).
5. Si tu modifies les scopes plus tard, réinstalle l'app.

## 2. Variables d'environnement

Dans `.env` (jamais commité) :

```
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
PUBLIC_BASE_URL=https://<ton-domaine-public-https>
```

`PUBLIC_BASE_URL` doit être une URL HTTPS publique qui sert la page `/join/` (voir T-011 ; tunnel type cloudflared ou ngrok). Le script construit `join_url = <PUBLIC_BASE_URL>/join/?id=<id>&k=spike`. Il charge les variables du shell : exporte-les, par exemple `set -a; . ./.env; set +a`.

## 3. Lancer le spike

```
make slack-spike                                  # écoute /callme (Ctrl+C = écrit le rapport et termine les appels)
uv --directory backend run python ../scripts/slack_spike.py --dm U0123ABCD   # appel sortant, sans slash command (Q4), puis quitte
uv --directory backend run python ../scripts/slack_spike.py --dm U0123ABCD --listen   # idem, puis reste connecté (pour call_rejected, Q5)
```

Dans Slack : tape `/callme point rapide` dans un canal public, un canal privé et un DM avec le bot (invite le bot dans le canal : `/invite @Voicelab`). Le script journalise chaque observation et réécrit `docs/spike-results.json` à chaque événement. Ce fichier ne contient aucun secret : tu peux le commiter dans la PR de preuves.

Un seul process à la fois : une deuxième instance ouvrirait une deuxième connexion Socket Mode et Slack répartirait les événements entre les deux.

## 4. Les 6 questions

Pour chacune : ce qu'il faut observer, ce que le script enregistre dans `docs/spike-results.json` (clé `questions.<clé>`), et où écrire la réponse. Réponse = OUI / NON / PARTIEL + commentaire.

| # | Question | À observer | Ce que le code enregistre | Réponse (à remplir) |
| --- | --- | --- | --- | --- |
| 1 | La carte d'appel s'affiche-t-elle avec un bouton pour rejoindre, dans un canal et dans un DM ? | Après `/callme` : une carte « appel » avec bouton Join apparaît-elle ? Dans canal public, canal privé, DM avec le bot, DM multi-personnes. Le repli `in_channel` a-t-il servi ? | `q1_card_with_join_button` : résultat de `calls.info`, de `chat.postMessage` (ok/erreur, type de conversation), repli `respond_in_channel_fallback` | |
| 2 | Le clic ouvre-t-il bien la `join_url` dans le navigateur ? | Clique sur le bouton : la page `/join/?id=...&k=spike` s'ouvre-t-elle dans le navigateur (bureau et mobile) ? Slack ouvre-t-il un navigateur externe ou une fenêtre interne ? | `q2_join_url_opens_browser` : `join_url` envoyée et `join_url` renvoyée par `calls.add` | |
| 3 | L'invité (`users=[slack_id]`) reçoit-il une notification mobile, ou seulement la carte ? | Utilise un second compte sur mobile : notification push, sonnerie, ou simple message ? | `q3_mobile_notification` : liste `users` envoyée à `calls.add` | |
| 4 | L'app peut-elle créer l'appel seule (DM, sans que l'utilisateur ait tapé `/callme`) ? | Lance `--dm U...` : la carte arrive-t-elle dans le DM ? Quelle erreur sinon ? | `q4_app_initiated_dm` : `ok`, `dm_channel_id`, `call_id` ou le code d'erreur Slack | |
| 5 | `call_rejected` arrive-t-il en Socket Mode ? | Avec `--dm U... --listen`, l'invité clique sur Refuser/Decline sur la carte : le log affiche-t-il l'événement ? Teste aussi dans un canal. | `q5_call_rejected_socket_mode` : `received`, `call_id`, `user_id`, `channel_id`, `external_unique_id` | |
| 6 | Un workspace gratuit ou sandbox suffit-il ? | Plan du workspace utilisé (gratuit, Pro, sandbox développeur) ; toute erreur liée au plan ou à l'enterprise. | `q6_free_or_sandbox_workspace` : `auth.test` (team, enterprise) et erreurs d'API ; `meta.workspace` | |

Décision : Q1 **et** Q2 = OUI => on continue. Q1 ou Q2 = NON => stop et rapport. Q3 à Q6 ajustent seulement le périmètre (voir `docs/spec/build-brief.md`, section 2).

## 5. Captures d'écran

À ajouter dans `docs/spike-screenshots/` (sans informations personnelles ni jeton) :

- [ ] Carte d'appel dans un canal public
- [ ] Carte d'appel dans un canal privé ou un DM (ou repli `in_channel`)
- [ ] Carte d'appel dans le DM ouvert par `--dm`
- [ ] Clic sur le bouton : navigateur sur la page `/join/` (bureau)
- [ ] Même chose sur mobile, et notification mobile (Q3)
- [ ] Log du script montrant `call_rejected` (Q5)

## 6. Points à surveiller (écarts possibles avec la documentation)

- `calls.add` avec un jeton bot : `created_by` est obligatoire hors jeton utilisateur ; le script y met le demandeur. Si Slack refuse (`invalid_created_by`, `not_authorized`), c'est un résultat à noter.
- La page de l'événement `call_rejected` précise qu'il n'est émis que pour un appel partagé en DM et déplié grâce à `link_shared`. Le brief demande de ne pas s'abonner à `link_shared` tant que la Phase 0 ne montre pas qu'il est nécessaire : si Q5 est NON dans ce montage, note-le, c'est probablement la cause.
- Un `calls.add` appelé sans `users` ou avec des utilisateurs inconnus renvoie `user_not_found`.
- Le script appelle `calls.end` en quittant, pour ne pas laisser d'appels ouverts.

## 7. Documentation consultée (2026-11-29)

- Guide : <https://docs.slack.dev/apis/web-api/using-the-calls-api/>
- <https://docs.slack.dev/reference/methods/calls.add>
- <https://docs.slack.dev/reference/methods/calls.update>
- <https://docs.slack.dev/reference/methods/calls.end>
- <https://docs.slack.dev/reference/methods/calls.info>
- <https://docs.slack.dev/reference/methods/calls.participants.add>
- <https://docs.slack.dev/reference/methods/calls.participants.remove>
- Événement : <https://docs.slack.dev/reference/events/call_rejected>
- Slash commands : <https://docs.slack.dev/interactivity/implementing-slash-commands>
- <https://docs.slack.dev/reference/methods/chat.postMessage>
- <https://docs.slack.dev/reference/methods/conversations.open>
- Manifest : <https://docs.slack.dev/reference/app-manifest> et <https://docs.slack.dev/app-manifests/configuring-apps-with-app-manifests>
- Bolt Python, Socket Mode asynchrone : <https://docs.slack.dev/tools/bolt-python/concepts/socket-mode>
- Bloc `call` : la page de référence dédiée du Block Kit n'a pas pu être récupérée (404) ; le format `{"type": "call", "call_id": "..."}` vient du guide ci-dessus et du modèle `CallBlock` du SDK Python (<https://docs.slack.dev/tools/python-slack-sdk/reference/models/blocks/blocks.html>).
