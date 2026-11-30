# Page publique `/join/` (T-038)

La page `/join/` est servie par l'export statique de l'admin (`admin/out/join/index.html`, voir [admin-scaffold.md](admin-scaffold.md)) : elle fonctionne sans Node. Elle est **publique** : elle n'envoie ni ne lit jamais la clé d'administration. Spécification : `docs/spec/build-brief.md`, sections 3 (étapes 3 et 4), 8 et 11 (scénarios A, E, G). L'API qu'elle appelle est décrite dans [calls-api.md](calls-api.md), le token dans [livekit-integration.md](livekit-integration.md), la voix de l'agent dans [agent-worker.md](agent-worker.md). La page jetable du spike (`scripts/join_test/index.html`) reste en place pour le spike ([spike-slack-calls.md](spike-slack-calls.md)).

## Parcours

1. L'API crée l'appel et renvoie `join_url` = `<PUBLIC_BASE_URL>/join/?id=<id>&k=<clé>` (la clé n'apparaît que dans cette réponse).
2. Au chargement, la page lit `id` et `k` (requête, ou fragment `#id=...&k=...`), **garde la clé en mémoire seulement** et la retire aussitôt de la barre d'adresse (`history.replaceState`, même entrée d'historique). La politique `Referrer-Policy: no-referrer` est envoyée **en en-tête HTTP** par l'API sur toutes les réponses statiques (voir « Fuites de la clé »), la balise `<meta name="referrer">` n'étant qu'un complément. Rien n'est consommé : ni requête vers `/join`, ni micro, ni connexion.
3. Au clic sur « Rejoindre » (seul endroit où la clé est utilisée) :
   1. création et reprise (`resume()`) d'un `AudioContext`, de façon **synchrone** dans le gestionnaire de clic ;
   2. demande du **microphone en premier** (`getUserMedia`) : un refus ne brûle pas la clé ;
   3. échange `POST /v1/calls/{id}/join` avec `{key}` par un client **public** (aucun en-tête `Authorization`, ni cookie, ni `Referer`) ;
   4. connexion à `livekit_url` avec `livekit-client`, la piste du micro déjà obtenue est publiée ;
   5. affichage : état de connexion, vumètre, couper le micro, « Raccrocher », sous-titres.
4. L'appel passe `active` côté API par le webhook `participant_joined`. « Raccrocher » déconnecte ; l'API termine l'appel par le webhook (`participant_left`).
5. Fin : écran neutre « Appel terminé » (pas de redirection), durée affichée.

### Pourquoi le micro avant l'échange

La clé est à usage unique. Si on l'échangeait d'abord, un micro refusé (ou absent, ou occupé) laisserait un appel `ringing` avec une clé brûlée et un lien mort. Demander le micro d'abord laisse la clé intacte : après avoir autorisé le micro, « Réessayer » reprend avec la même clé. La piste obtenue n'est pas arrêtée puis redemandée : elle est **transmise à LiveKit** (`LocalAudioTrack` publiée avec la source `microphone`). Sur iOS Safari cela évite une deuxième demande d'autorisation après l'échange réseau, quand le geste de l'utilisateur est déjà loin. Le micro est arrêté dès qu'une erreur survient, et à la fin de l'appel.

### Remarques iOS / Safari

- `getUserMedia`, la création de l'`AudioContext` et son `resume()` sont lancés dans le gestionnaire de clic, avant tout `await` réseau (règle des gestes utilisateur de WebKit).
- Après la connexion, `room.startAudio()` est appelé ; si le navigateur bloque quand même la lecture (`AudioPlaybackStatusChanged`), un bouton « Activer le son » apparaît : un toucher suffit.
- Le micro n'est autorisé qu'en **contexte sécurisé** : HTTPS (ou `localhost`). Sur une page `http://` d'une autre adresse, `navigator.mediaDevices` n'existe pas : la page le détecte **au chargement** et affiche « HTTPS requis » sans rien consommer. En production `LIVEKIT_PUBLIC_URL` doit être en `wss://` : la page **refuse** une `livekit_url` en `ws://` quand elle-même est en HTTPS (sur une page `http://localhost`, `ws://` est accepté pour le développement).
- Le lien s'ouvre souvent depuis l'application Slack mobile, dans une vue web intégrée dont la gestion du micro varie. Le comportement n'a pas pu être vérifié sans téléphone (voir plus bas) ; les messages de micro refusé renvoient vers les réglages du navigateur.
- Recharger la page efface la clé (elle n'est qu'en mémoire et l'adresse a été nettoyée) : « Ce lien d'appel est incomplet ». C'est voulu : un rechargement ne peut jamais rejouer une clé.

## Machine à états (`src/lib/join/controller.ts`, logique pure testée sous Node)

```
idle -> ready -> requesting-mic -> exchanging -> connecting -> connected -> ended
          \-> error (lien incomplet, contexte non sécurisé, navigateur non pris en charge)
requesting-mic | exchanging | connecting -> error
requesting-mic -> ready (« Annuler » : la clé n'a pas été envoyée) ; exchanging | connecting -> ended (« Annuler » : la clé a peut-être été consommée)
connected -> ended (raccrocher, salle supprimée par l'agent, participant retiré) | error (autre onglet, connexion perdue)
```

Les effets de bord (micro, échange, SDK, vumètre, horloge) sont injectés ; React n'est qu'une fine couche (`src/components/join/*`, `use-join.ts`). Aucune relance automatique. Chaque tentative a un numéro : les événements d'une tentative remplacée ou d'une `Room` fermée sont ignorés (garde `r === live` dans `livekit-session.ts`, leçon de la page du spike).

| Module | Rôle |
| --- | --- |
| `params.ts` | lecture de `id` et `k` (requête puis fragment), validation de forme, capture unique (le mode strict de React exécute deux fois les effets), nettoyage de la barre d'adresse |
| `environment.ts` | contexte sécurisé, `getUserMedia`, `RTCPeerConnection`, `WebSocket` ; contrôle de `livekit_url` (`wss://`) |
| `exchange.ts` | `POST /v1/calls/{id}/join` par `openapi-fetch` sans middleware (`credentials: omit`, `referrerPolicy: no-referrer`), `Retry-After` |
| `mic.ts` | erreurs de `getUserMedia` vers un type stable, calcul du niveau (RMS) |
| `disconnect.ts` | raisons de déconnexion LiveKit et erreurs de connexion vers un type |
| `captions.ts` | sous-titres : fusion par segment, plafonds, nettoyage |
| `messages.ts` | tous les messages français (table fixe) |
| `livekit-session.ts` | **seul** module qui importe `livekit-client` (chargé par `import()` : jamais pendant le prérendu) |
| `browser-deps.ts` | effets de bord réels (micro, `AudioContext`, vumètre `requestAnimationFrame`) |
| `controller.ts` | la machine à états |

## Messages affichés

Aucun texte du serveur, du SDK, ni la clé ou le token n'est jamais affiché : chaque cas correspond à un message fixe. « Réessayer » signifie que la clé (ou le token) reste utilisable.

| Situation | Message (résumé) | Réessayer |
| --- | --- | --- |
| Lien sans `id` ou `k` (ou page rechargée) | « Ce lien d'appel est incomplet… » | non |
| Page non sécurisée (http hors localhost) | « HTTPS requis… » (au chargement, sans consommer) | non |
| Navigateur sans WebRTC ou micro | « Ce navigateur ne peut pas passer un appel vocal… » | non |
| Micro refusé / absent / occupé / autre | message dédié, « le lien n'a pas été utilisé » | oui |
| 410 `join_gone` (inconnu, utilisé, expiré, appel fini) | « Ce lien d'appel a expiré ou a déjà été utilisé. Demandez un nouvel appel. » | non |
| 429 | « Trop de tentatives. Patientez N s… » (`Retry-After` si lisible) | non |
| 422 / 404 | « Le lien d'appel n'est pas valide… » | non |
| 5xx | « Le serveur a rencontré une erreur… » | non |
| Réseau coupé pendant l'échange | « Impossible de joindre le serveur… » | oui (si la requête n'est pas arrivée, la clé est intacte ; sinon le serveur répond 410) |
| Réponse inattendue, `livekit_url` en `ws://` sur HTTPS | « Réponse inattendue du serveur… » | non |
| Échec de connexion LiveKit (délai, réseau) | « La connexion à l'appel a échoué… » | oui (même token, tant qu'il n'a pas expiré : 5 min) |
| Salle pleine, vue par le SDK comme une fermeture de la WebSocket | « La connexion à l'appel a été refusée. Cet appel est peut-être déjà en cours dans un autre onglet ou appareil… » | oui |
| Salle pleine annoncée explicitement (`JOIN_FAILURE`) | « Cet appel est déjà en cours dans un autre onglet ou appareil. » | non |
| `DUPLICATE_IDENTITY` (un autre onglet a repris l'appel) | « Cet appel a été rejoint depuis un autre onglet ou appareil. Celui-ci a été déconnecté. » | non |
| `ROOM_DELETED` (l'agent a terminé l'appel) | écran **« Appel terminé »** : « L'assistant ou le serveur a mis fin à l'appel. » (pas une erreur) | |
| `PARTICIPANT_REMOVED` (raccrochage côté API ou canal) | « Appel terminé » : « L'appel a été terminé. » | |
| Raccrocher | « Appel terminé » : « Vous avez raccroché. » + durée | |
| Autre déconnexion (arrêt serveur, signal perdu) | « La connexion a été interrompue et l'appel est terminé… » | non |
| Reconnexion automatique du SDK | ligne d'état « Connexion instable, reconnexion en cours… » | |

Les erreurs restent affichées après la déconnexion (pas d'écran vidé) ; les sous-titres aussi.

**Constat sur le vrai serveur (livekit-server v1.13.11, livekit-client 2.24.1)** : avec `max_participants=1`, un deuxième humain n'est pas refusé par une erreur HTTP. Le serveur ferme la WebSocket après coup (journal : `room has exceeded its max participants`) ; le SDK, dont la vérification `/rtc/v1/validate` réussit (token et salle valides), la remonte comme `ConnectionError` de type `WebSocket` (« could not establish signal connection »). C'est indiscernable d'un proxy qui casserait les WebSocket ; le message est donc volontairement prudent et mentionne l'autre onglet ou appareil. Le cas « `JOIN_FAILURE` explicite » (leave request) est géré aussi, avec le message définitif demandé par le ticket.

## Sous-titres (`lk.transcription`)

Les sous-titres viennent des flux texte du sujet `lk.transcription`, publiés par l'agent (`livekit-agents` 1.9.0, `room_io/_output.py` : un flux par segment de parole, `lk.segment_id`, `lk.transcribed_track_id`, `lk.transcription_final` posé par l'en-tête puis par la clôture du flux). La page enregistre `room.registerTextStreamHandler('lk.transcription', …)` **avant** la connexion, lit chaque flux par morceaux et **remplace** le texte du segment par ce que le flux a accumulé ; l'attribut final est relu après la clôture (`reader.info.attributes` inclut la clôture). Le locuteur : l'identité de l'expéditeur du flux égale à l'identité locale (`user-<call_id>`) donne « Vous », sinon « Assistant » (l'agent publie la transcription de l'utilisateur au nom de l'identité de l'utilisateur). Le texte est rendu comme texte React (jamais en HTML), nettoyé des caractères de contrôle, plafonné (40 segments, 1500 caractères chacun). Le conteneur est un `role="log"` avec `aria-live="off"` : le lecteur d'écran entend déjà l'audio. Le jeton de join n'a pas le droit de publier des données : la page ne fait que lire.

## Accessibilité et interface

`lang="fr"`, thème clair/sombre automatique (mêmes variables que l'admin), cibles tactiles d'au moins 48 px, une seule ligne d'état polie (`role="status"`) pour la progression et un `role="alert"` pour l'erreur, focus déplacé sur le titre à chaque changement d'écran, anneau de focus visible, aucun défilement horizontal à 320 px, pas d'animation (le vumètre est un indicateur, pas une décoration ; il s'arrête au raccrochage et ne tourne pas hors appel). Le vumètre est masqué aux technologies d'assistance (le bouton et la ligne d'état portent l'information).

## Sécurité : vérifications

- Pas de `localStorage` ni `sessionStorage` écrits par la page ; la règle ESLint existante reste active. `grep localStorage admin/out` trouve uniquement le bloc `livekit-client` (la bibliothèque `loglevel` du SDK *lit* `localStorage["loglevel"]` et ne l'écrit que si le code appelle `setLogLevel`, ce que la page ne fait pas) ; le test de bout en bout vérifie que `localStorage` et `sessionStorage` sont **vides** après un appel complet.
- Clé et token ne sont jamais journalisés : le test capture la console de la page et vérifie leur absence (le SDK masque lui-même `access_token` dans ses journaux ; en cas d'échec de la WebSocket, c'est **Chromium** qui écrit l'URL de la WebSocket, token compris, dans sa console : message local au navigateur de l'utilisateur, hors de portée de la page).
- Graphe du bundle : aucun module de l'admin (`@/lib/api`, `@/lib/auth`) n'est importé par `src/lib/join/*` ni par `src/components/join/*` ; dans le test, les fichiers JavaScript réellement chargés par `/join/` ne contiennent ni `voicelab.adminKey` ni le texte de l'écran de connexion de l'admin.
- Pas de requête tierce : le SDK est empaqueté (un fichier de `_next/static/chunks/`), le test vérifie que toutes les requêtes vont vers `localhost` / `127.0.0.1`.
- `Cache-Control: no-cache` sur `/join/` (montage statique de l'API) ; `_next/static/` est immuable.
- La requête d'échange : pas d'`Authorization`, pas de cookie, pas de `Referer`, la clé seulement dans le corps JSON.
- `Referrer-Policy: no-referrer` en **en-tête** sur toutes les réponses du montage statique (`static.py`, test dédié) : la balise `<meta name="referrer">` de Next est placée *après* les balises de feuille de style et de scripts dans le `<head>`, donc trop tard pour les requêtes de CSS et de JS, qui portaient `Referer: .../join/?id=...&k=<clé>` (journaux d'accès d'un proxy compris). L'en-tête s'applique à tout le document. Le test de bout en bout vérifie qu'aucun en-tête d'aucune requête (`Referer` compris) ne contient la clé.
- Politique `Content-Security-Policy` : voir la note de [admin-scaffold.md](admin-scaffold.md) (scripts en ligne de Next, `script-src 'self'` seul casserait la page). Une CSP future devra aussi autoriser `connect-src` vers `livekit_url` (`wss:`) et vers l'API, et `media-src blob:`.
- Côté API (changement minimal de ce ticket) : `Access-Control-Expose-Headers: Retry-After`, pour que la page servie depuis une autre origine lise l'attente d'un 429.

## Fuites de la clé : ce qui reste, et la suite

- **Ligne de requête des journaux** : avec le lien sous forme de requête (`/join/?id=...&k=...`, tel que l'API le fabrique), la clé figure dans la ligne `GET /join/?id=...&k=...` des journaux d'accès du serveur, du proxy (Traefik) et de tout équipement intermédiaire. Elle est à usage unique et expire en 5 minutes, ce qui limite le risque, mais ne l'annule pas. **Suite à faire** : faire émettre par l'API un `join_url` avec la clé dans le **fragment** (`/join/?id=...#k=...`) ; un fragment n'est jamais envoyé au serveur, et la page le lit déjà (`parseJoinParams`). Non fait ici : cela change le contrat de `join_url` (calls-api.md, cartes Slack, tests).
- **Autre hébergeur de `out/`** : l'API envoie `Referrer-Policy: no-referrer` en en-tête. Tout autre serveur ou CDN qui sert `admin/out/` (ou un proxy qui réécrit les en-têtes) **doit** envoyer le même en-tête sur toutes les réponses, au moins pour `/join/` ; sinon les requêtes de CSS et de JS de la page portent la clé dans `Referer`.
- **Historique des performances du navigateur** : `performance.getEntries()` (entrée de navigation) conserve l'URL d'origine avec la clé pendant toute la vie de la page, malgré `replaceState`. Seul un script de la même origine peut le lire ; la page n'en charge aucun d'extérieur. Information, pas de correctif.
- **Le lien d'origine reste dans Slack** : la barre d'adresse est nettoyée, donc « ouvrir dans le navigateur » depuis la vue intégrée donne une page `/join/` sans clé (« lien incomplet »). Les messages de navigateur non pris en charge et de micro refusé disent de rouvrir le lien du message d'origine dans Safari ou Chrome.
- **Journal du SDK** : `livekit-client` est ramené au niveau « warn » par `getLogger(nom).setDefaultLevel('warn')` pour chaque journal nommé. `setLogLevel` n'est pas utilisé : il écrit le niveau dans `localStorage` (bibliothèque `loglevel`).

## Versions

`livekit-client` **2.24.1** (publiée le 2026-11-14, plus de deux semaines avant le choix ; 2.25.0 date du 2026-11-20, donc trop récente), épinglée exactement dans `admin/package.json` et `admin/pnpm-lock.yaml`. Compatible avec le serveur épinglé v1.13.11 : le test de bout en bout se connecte à un vrai `livekit-server` v1.13.11 (protocole client 18). Dépendance transitive `jose` : la 6.2.18 (2026-11-18) a moins de deux semaines, elle est ramenée à **6.2.17** par `overrides` dans `admin/pnpm-workspace.yaml` (pnpm 12 ne lit plus `pnpm.overrides` de `package.json`), lockfile régénéré. La version 2.23.0 du spike chargeait le SDK depuis un CDN avec SRI ; ici il est empaqueté, donc sans SRI ni requête tierce.

## Test de bout en bout (hors CI)

Script : `scripts/e2e_join_page.mjs` (+ `scripts/e2e_join_fake_provider.py`, faux fournisseur TTS, et `scripts/e2e_join_captions.py`, faux agent de sous-titres). Il démarre, sur des ports libres et dans un dossier temporaire, un vrai `livekit-server` (webhook vers l'API, `room.auto_create: false`), le faux fournisseur, `voicelab-api` (SQLite temporaire, `ADMIN_API_KEY` aléatoire, `ADMIN_DIST_DIR=admin/out`) et, avec `--with-agent`, le **vrai** agent (`python -m voicelab.agent.worker dev`) ; puis il pilote Chromium sans interface (micro simulé) avec Playwright. Il n'arrête que les processus qu'il a lancés.

```
cd admin && pnpm install --frozen-lockfile && pnpm build && cd ..
(cd backend && uv sync --frozen)
LIVEKIT_SERVER_BIN=/chemin/livekit-server node scripts/e2e_join_page.mjs --with-agent
# options : --only=AE (certains scénarios), PLAYWRIGHT_MODULE, BACKEND_PYTHON, E2E_DIR
```

Résultat de la dernière exécution : **64 vérifications sur 64** (agent réel, Chromium headless, livekit-server v1.13.11). Scénarios :

- **A. Parcours complet** à 320 px : la clé disparaît de la barre d'adresse après le chargement ; aucune requête vers `/join` avant le clic (2 s d'attente) ; appel encore `ringing` ; au clic, un seul échange sans `Authorization` ni `Referer`, clé seulement dans le corps ; l'appel devient `active` (webhook) ; l'accueil parlé de l'agent atteint le navigateur (énergie audio entrante mesurée par `getStats`) et ses sous-titres s'affichent ; l'audio du micro part ; le vumètre bouge ; couper le micro ramène le vumètre à zéro, le réactiver le rétablit ; second onglet avec le même lien : message 410 exact, le premier onglet continue ; recharger une page nettoyée : « lien incomplet » ; « Raccrocher » : écran « Appel terminé » avec durée, boucle `requestAnimationFrame` arrêtée, appel `completed` avec `duration_s` ; ni clé ni token dans la console, le DOM ou les URLs, et la clé dans aucun en-tête (`Referer` compris) d'aucune requête ; stockage vide ; pas de requête tierce ; pas de code admin dans les fichiers chargés.
- **B. Micro refusé** : message dédié, aucune requête vers `/join`, appel toujours `ringing` ; après autorisation, « Réessayer » se connecte avec la même clé (un seul échange). Chromium sans interface ne peut pas afficher d'invite (`getUserMedia` répond `NotSupportedError`) : le refus est donc **injecté** au niveau de l'API (`NotAllowedError`, exactement l'erreur d'un refus utilisateur). Le comportement d'une vraie invite reste à voir sur un téléphone.
- **C. Clé expirée** (ligne `join_key.expires_at` passée dans la base), **mauvaise clé**, **lien sans paramètres** : même message 410, ou « lien incomplet ».
- **D. 429** : 30 échecs sur le même appel puis la page avec une clé fausse : « Patientez N s » ; une clé **valide** passe encore (comportement documenté de l'API).
- **E. Salle pleine** (token d'une autre identité dans la salle d'un appel en cours, injecté par interception de la réponse d'échange) : vrai refus de LiveKit, message sur l'autre onglet, « Réessayer » réutilise le token sans second échange ; **même identité** depuis un autre onglet : l'ancien onglet affiche le message `DUPLICATE_IDENTITY` et son vumètre s'arrête ; **appel terminé par l'API** : écran « Appel terminé », sans alerte.
- **F. Sous-titres** : un faux participant publie des flux `lk.transcription` comme l'agent (segment de l'agent en trois morceaux, segment au nom de l'utilisateur, HTML) : « Assistant » et « Vous » corrects, HTML affiché comme texte, journal sans annonce, sous-titres conservés à la fin.
- **G. Autre origine** : la page servie depuis `http://localhost:<port>` avec `config.json` `apiBaseUrl` vers l'API : l'échange fonctionne si l'origine est dans `CORS_ORIGINS`, sans `Authorization` ; origine non listée : message réseau, clé non consommée, « Réessayer » proposé ; `Retry-After` lisible entre origines ; origine non sécurisée (adresse IP non locale en http) : « HTTPS requis » au chargement, aucune requête.
- **H. En-têtes et thème** : `Cache-Control: no-cache` sur `/join/`, thème sombre, bouton accessible au clavier avec anneau de focus.

### Ce qu'il faut encore voir sur un vrai téléphone ou avec de vrais fournisseurs

- Invite de permission réelle du micro (iOS Safari, Chrome Android, vue web de Slack), y compris un refus définitif et la reprise.
- Lecture audio sous iOS (`startAudio`, bouton « Activer le son »), changement de sortie (Bluetooth), écran verrouillé et passage en arrière-plan.
- Voix réelle de l'agent et sous-titres de l'utilisateur issus d'un vrai STT (le test couvre le chemin d'identité avec un faux flux, pas un vrai STT).
- HTTPS et `wss://` réels (Traefik, certificat), réseaux mobiles et pare-feu (TURN/TLS).

## Sources lues avant le code

- livekit-client, référence JS (classes `Room`, `RoomEvent`, `ConnectionState`, `DisconnectReason`) : https://docs.livekit.io/reference/client-sdk-js/ , https://docs.livekit.io/reference/client-sdk-js/classes/Room.html , https://docs.livekit.io/reference/client-sdk-js/enums/DisconnectReason.html
- Flux de texte (`registerTextStreamHandler`, lecteur, attributs) : https://docs.livekit.io/transport/data/text-streams/
- Transcriptions de l'agent (`lk.transcription`, `lk.transcribed_track_id`, `lk.segment_id`, `lk.transcription_final`) : https://docs.livekit.io/agents/multimodality/text/ et le code installé `livekit/agents/voice/room_io/_output.py` (1.9.0)
- Publication du micro, `setMicrophoneEnabled`, attachement des pistes audio (`attach()`/`detach()`), reconnexion : https://docs.livekit.io/transport/media/ et https://docs.livekit.io/home/client/connect/
- `startAudio` et la lecture bloquée par la politique d'autoplay : https://docs.livekit.io/reference/client-sdk-js/classes/Room.html (`startAudio`, `canPlaybackAudio`, `AudioPlaybackStatusChanged`)
- `getUserMedia` et contexte sécurisé : https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia et https://developer.mozilla.org/en-US/docs/Web/Security/Secure_Contexts
- Autoplay et `AudioContext` (geste utilisateur, `resume()`) : https://developer.mozilla.org/en-US/docs/Web/API/Web_Audio_API/Best_practices#autoplay_policy
- Safari et iOS (permissions du micro, lecture audio) : https://webkit.org/blog/6784/new-video-policies-for-ios/
- Next.js, export statique, `metadata`, `referrer` : https://nextjs.org/docs/app/guides/static-exports et https://nextjs.org/docs/app/api-reference/functions/generate-metadata#referrer
- `Referrer-Policy` et `<meta name="referrer">` : https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Referrer-Policy
- `history.replaceState` : https://developer.mozilla.org/en-US/docs/Web/API/History/replaceState
- API de join : [calls-api.md](calls-api.md) ; token et identité : [livekit-integration.md](livekit-integration.md) ; agent : [agent-worker.md](agent-worker.md)
