# Spike Phase 0 : Slack Calls API (go/no-go)

Objectif : savoir, sur un vrai workspace, si une carte d'appel s'affiche et si son bouton ouvre notre `join_url` (questions 1 et 2). Un NON sur Q1 ou Q2 arrête tout le projet (voir `.project/README.md`). Les réponses sont à remplir par toi (ticket T-012) ; ce document est livré avec les réponses vides.

L'adaptateur de production (T-040) est décrit dans [slack-adapter.md](slack-adapter.md) : ses réglages `SLACK_CALL_CREATED_BY` et `SLACK_CALL_INVITE_USER` permettent d'appliquer les réponses Q3 et Q5 sans modifier le code.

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
# Compte B (le second compte, l'invité) pour /callme ; voir la section 4
SPIKE_INVITEE_ID=U0BBBBBBB
# Compte A (créateur de l'appel) pour --dm
SPIKE_CALLER_ID=U0AAAAAAA
```
`PUBLIC_BASE_URL` doit être une URL HTTPS publique qui sert la page `/join/` (voir T-011 ; tunnel type cloudflared ou ngrok). Le script construit `join_url = <PUBLIC_BASE_URL>/join/?id=<id>&k=spike`. Il charge les variables du shell : exporte-les, par exemple `set -a; . ./.env; set +a`.

## 3. Lancer le spike

```
make slack-spike                                  # écoute /callme (Ctrl+C = écrit le rapport et termine les appels)
uv --directory backend run python ../scripts/slack_spike.py --dm U0BBBBBBB --from U0AAAAAAA            # appel sortant, sans slash command (Q4), puis quitte
uv --directory backend run python ../scripts/slack_spike.py --dm U0BBBBBBB --from U0AAAAAAA --listen   # idem, puis reste connecté (call_rejected, Q5)
uv --directory backend run python ../scripts/slack_spike.py --end R0123ABCD                            # termine un appel resté actif (calls.end)
uv --directory backend run python ../scripts/slack_spike.py --dm U0BBBBBBB --from U0AAAAAAA --no-users  # variante Q3 : sans `users` dans calls.add
```

`--end` n'a besoin que de `SLACK_BOT_TOKEN` (ni `PUBLIC_BASE_URL` ni `SLACK_APP_TOKEN`) et ne se combine pas avec `--dm` ni `--listen`. Le mode écoute (`make slack-spike`) accepte aussi `--no-users`.

**Variante `--no-users` (Q3).** Par défaut, le script envoie `users=[invité]` à `calls.add`, ce qui enregistre l'invité comme participant de l'appel ; Slack peut alors ne pas faire sonner ni notifier cet invité, ce qui donnerait un faux NON sur Q3. **Si Q3 est NON, relance le test avec `--no-users`** (l'invité n'est alors pas pré-enregistré) et compare. Le rapport indique la variante utilisée : `meta.users_variant` et `users_variant` (`with_users` ou `no_users`) dans `q3_mobile_notification`. Note les deux résultats dans la réponse à Q3.

`--dm B` invite B et ouvre le DM avec lui ; `--from A` est le `created_by` envoyé à `calls.add` (obligatoire avec un jeton bot). Sans `--listen`, le script quitte et **l'appel reste actif** dans Slack : il affiche la commande `--end <call_id>` à lancer pour le terminer.

**Important pour Q3 et Q5 : créateur et invité doivent être deux comptes différents.** Si la même personne est `created_by` et invitée, Slack ne la notifie probablement pas et ne lui propose pas de refuser : on obtiendrait de faux NON. Utilise un second compte (B) sur un second appareil.

- Slash command : le demandeur (celui qui tape `/callme`) est toujours le créateur. Pour inviter un autre compte, renseigne `SPIKE_INVITEE_ID` (B) ; sans cette variable, le demandeur est aussi l'invité (le script le signale par un avertissement et `caller_is_invitee: true` dans le rapport : résultats Q3/Q5 non fiables).
- `--dm` : `--from` (ou `SPIKE_CALLER_ID`) est obligatoire.

Dans Slack : tape `/callme point rapide` dans un canal public, un canal privé et un DM avec le bot (invite le bot dans le canal : `/invite @Voicelab`). Le script journalise chaque observation et réécrit `docs/spike-results.json` à chaque événement. Ce fichier ne contient aucun jeton (toute valeur de la forme `xox...-` / `xapp-...` est masquée avant écriture), mais il contient des identifiants de workspace, d'utilisateurs et de canaux (`T...`, `U...`, `C...`, `D...`). Il est **ignoré par git** (`.gitignore`) : il ne sera jamais commité par erreur. Si tu veux garder une trace dans la PR de preuves, commite à la main une copie **anonymisée** (identifiants remplacés par des valeurs fictives), sous un autre nom.

Un seul process à la fois : une deuxième instance ouvrirait une deuxième connexion Socket Mode et Slack répartirait les événements entre les deux.

## 3 bis. Page de test `/join` (T-011, jetable)

Page statique `scripts/join_test/index.html` (la vraie page est T-038, décrite dans [join-page.md](join-page.md) ; celle-ci reste pour le spike) : elle charge `livekit-client` 2.23.0 depuis jsDelivr (version épinglée, avec SRI), demande le micro, affiche un vumètre, des boutons Couper le micro / Raccrocher et l'état de la connexion en français. Elle n'utilise ni suivi ni stockage local. L'URL et le jeton sont préremplis au chargement mais ne sont utilisés qu'au clic sur **Rejoindre** (les paramètres `id` et `k` de la `join_url` du spike sont acceptés et ignorés ; les champs peuvent aussi être collés à la main).

```
make join-test        # sert la page sur http://localhost:8080/ (et /join/) ; localhost est un contexte sécurisé
set -a; . ./.env; set +a
uv --directory backend run python ../scripts/dev_token.py spike-room alice --create-room
```

`--create-room` crée la salle par l'API LiveKit (idempotent) : le serveur tourne avec `room.auto_create: false` (T-039), donc sans cela rejoindre une salle inexistante échoue en 404. L'adresse du serveur est `--api-url` ou `LIVEKIT_API_URL` (`ws://localhost:7880` par défaut).

`dev_token.py` crée un jeton de 10 minutes (`--ttl` en secondes) limité à la salle donnée, à partir de `LIVEKIT_API_KEY` et `LIVEKIT_API_SECRET`, sans jamais afficher le secret. Si `LIVEKIT_PUBLIC_URL` est défini, il affiche aussi l'adresse de la page à ouvrir (`PAGE_BASE_URL`, par défaut `http://localhost:8080`) avec `url` et `token` dans le fragment (`/#url=...&token=...`) : le fragment n'est pas envoyé au serveur web (pas de jeton dans son journal) ; la page le lit puis l'efface de la barre d'adresse. Le jeton reste visible dans le champ de la page et dans ce que tu copies.

**Important : la `join_url` du spike (`/join/?id=...&k=spike`), ouverte depuis la carte Slack, affiche la page avec les champs VIDES** (`id` et `k` sont ignorés). Pour le test sur téléphone (T-012), ouvre l'adresse affichée par `dev_token.py` avec `PAGE_BASE_URL=https://<tunnel-page>` et `LIVEKIT_PUBLIC_URL=wss://<tunnel-livekit>` définis, ou colle l'URL et le jeton à la main.

Test depuis un téléphone : mets un tunnel HTTPS devant le port 8080 (par exemple `cloudflared tunnel --url http://localhost:8080`) et un second pour 7880 (`wss://` pour `LIVEKIT_PUBLIC_URL`), puis `PUBLIC_BASE_URL=https://<tunnel-page>` pour que `join_url` pointe sur `/join/`. Voir `docs/runbook.md` (HTTPS, ports).

À vérifier :
- l'avertissement rouge « Contexte non sécurisé » n'apparaît pas (HTTPS ou localhost) ;
- le navigateur demande l'accès au microphone après le clic sur Rejoindre, pas au chargement ;
- le vumètre bouge quand tu parles, s'arrête après « Couper le micro » ;
- l'état passe à « Connecté » ; si le média échoue alors que la signalisation passe, c'est que le tunnel ne transporte que la signalisation : les ports média (UDP 7882, TCP 7881 vers `LIVEKIT_NODE_IP`) doivent être joignables directement.

## 4. Les 6 questions

Pour chacune : ce qu'il faut observer, ce que le script enregistre dans `docs/spike-results.json` (clé `questions.<clé>`), et où écrire la réponse. Réponse = OUI / NON / PARTIEL + commentaire. **Q3 et Q5 se testent avec un invité différent du créateur** (compte B, voir section 3).

| # | Question | À observer | Ce que le code enregistre | Réponse (à remplir) |
| --- | --- | --- | --- | --- |
| 1 | La carte d'appel s'affiche-t-elle avec un bouton pour rejoindre, dans un canal et dans un DM ? | Après `/callme` : une carte « appel » avec bouton Join apparaît-elle ? Dans canal public, canal privé, DM avec le bot, DM multi-personnes. Le repli `in_channel` a-t-il servi ? | `q1_card_with_join_button` : résultat de `calls.info`, de `chat.postMessage` (ok/erreur, type de conversation), repli `respond_in_channel_fallback` avec le `status_code` et le corps réels renvoyés par Slack | |
| 2 | Le clic ouvre-t-il bien la `join_url` dans le navigateur ? | Clique sur le bouton : la page `/join/?id=...&k=spike` s'ouvre-t-elle dans le navigateur (bureau et mobile) ? Slack ouvre-t-il un navigateur externe ou une fenêtre interne ? | `q2_join_url_opens_browser` : `join_url` envoyée et `join_url` renvoyée par `calls.add` | |
| 3 | L'invité (`users=[slack_id]`) reçoit-il une notification mobile, ou seulement la carte ? | Compte B (invité, différent du créateur A) sur mobile : notification push, sonnerie, ou simple message ? Si NON, relancer avec `--no-users`. | `q3_mobile_notification` : liste `users`, `users_variant` (`with_users`/`no_users`), `created_by` et `caller_is_invitee` envoyés à `calls.add` | |
| 4 | L'app peut-elle créer l'appel seule (DM, sans que l'utilisateur ait tapé `/callme`) ? | Lance `--dm U...` : la carte arrive-t-elle dans le DM ? Quelle erreur sinon ? | `q4_app_initiated_dm` : `ok`, `dm_channel_id`, `call_id` ou le code d'erreur Slack | |
| 5 | `call_rejected` arrive-t-il en Socket Mode ? | Avec `--dm U... --listen`, l'invité B (différent du créateur A) clique sur Refuser/Decline sur la carte : le log affiche-t-il l'événement ? Teste aussi dans un canal. | `q5_call_rejected_socket_mode` : `received`, `call_id`, `user_id`, `channel_id`, `external_unique_id` | |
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
- Le manifest déclare `features.app_home` (onglet Messages activé, accessible en écriture) pour que l'utilisateur puisse écrire au bot dans le DM ; sans cela Slack peut afficher « l'envoi de messages à cette appli est désactivé ».
- Le scope `users:read` est demandé par le manifest mais **le spike ne l'utilise pas** ; il sert à la recherche d'utilisateurs de l'adaptateur (T-040).
- Le script appelle `calls.end` sur les appels créés quand on le quitte avec Ctrl+C (mode écoute), et aussi si le démarrage échoue après la création d'un appel (connexion Socket Mode ou appel `--dm`). En mode `--dm` sans `--listen`, l'appel reste actif : utilise `--end`.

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
- LiveKit JS client SDK : <https://docs.livekit.io/reference/client-sdk-js/> ; jetons d'accès : <https://docs.livekit.io/home/get-started/authentication/>
