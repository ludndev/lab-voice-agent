# Benchmark de latence (LLM, STT, TTS)

Ticket T-062. Le script `scripts/bench_latency.py` mesure, pour un ou plusieurs endpoints compatibles OpenAI, le premier token du LLM, le temps de transcription du STT et le premier octet audio du TTS, puis produit un tableau Markdown comparatif. Objectif du brief (section 6) : de la fin de parole au premier son de l'agent, 1,5 s au plus en cloud-start, 3 s au plus en local. On mesure avant d'optimiser quoi que ce soit.

Le script ne refait aucune requête à la main : il appelle les sondes bornées de `voicelab.core.providers.probe` (celles du bouton « Tester » de l'admin, T-024). Mêmes requêtes, mêmes plafonds de lecture, aucune redirection suivie, erreurs assainies (statut HTTP et phrase standard, jamais un corps de réponse ni une URL). Le script répète ces sondes et calcule les statistiques.

## Utilisation

Depuis la racine du dépôt. Avec `make bench`, les chemins relatifs de `--config`, `--output` et `--json` partent du répertoire d'où `make` est lancé (le Makefile passe `--base-dir "$(CURDIR)"`), pas de `backend/`. Sans make, ils partent du répertoire courant, ou de `--base-dir DIR` s'il est donné ; un chemin absolu reste tel quel.

```bash
# Configuration courante de l'application (valeurs de l'admin, sinon environnement, sinon défauts du preset)
make bench

# Deux cibles nommées, passées en ligne de commande (guillemets obligatoires à cause de « | »)
export BENCH_CLOUD_API_KEY=...        # voir « Fournir les clés »
make bench BENCH_ARGS='--runs 5 \
  --target "cloud:llm=https://openrouter.ai/api/v1|MODELE,stt=https://openrouter.ai/api/v1|MODELE,tts=https://openrouter.ai/api/v1|MODELE|VOIX" \
  --target "local:llm=http://localhost:11434/v1|qwen2.5:1.5b,stt=http://localhost:8000/v1|MODELE,tts=http://localhost:8000/v1|MODELE|ff_siwis" \
  --output docs/bench-results.md --json docs/bench-results.json'

# Sans make
uv --directory backend run python ../scripts/bench_latency.py --help   # chemins relatifs : --base-dir "$PWD"
```

Options :

| Option | Rôle |
| --- | --- |
| `--target NOM:llm=URL\|MODELE,stt=URL\|MODELE,tts=URL\|MODELE\|VOIX` | Une cible en ligne (répétable). Chaque type est facultatif ; le TTS exige la voix. Le nom : une lettre puis lettres, chiffres, `_` ou `-` (32 au plus), `current` est réservé. |
| `--config FICHIER` | Fichier JSON ou TOML de profils nommés (voir ci-dessous). `--profile NOM` (répétable) en choisit certains, sinon tous. |
| `--current` | Ajoute la configuration résolue de l'application. C'est la cible par défaut quand ni `--target` ni `--config` n'est donné. |
| `--runs N` | Mesures par endpoint (1 à 100, défaut 5), après un tour de chauffe exclu. |
| `--timeout S` | Plafond par tour, en secondes, au plus 30 (plafond propre des sondes). |
| `--base-dir DIR` | Répertoire de référence des chemins relatifs de `--config`, `--output`, `--json` (défaut : répertoire courant ; `make bench` passe le répertoire d'invocation). |
| `--output CHEMIN` | Écrit le tableau Markdown (il est aussi affiché sur la sortie standard). |
| `--json CHEMIN` | Écrit les résultats bruts (sans clé, hôtes seulement). |
| `--no-stt`, `--no-tts` | Ne mesure pas ce type. |

Code de sortie : `0` si au moins une mesure a réussi, `1` si toutes ont échoué (le tableau est quand même produit), `2` pour une erreur d'usage ou de configuration (message sur la sortie d'erreur, sans trace), `130` après un Ctrl+C : les résultats déjà mesurés sont rendus (tableau marqué INTERRUPTED, `"interrupted": true` dans le JSON), sans trace.

Fichier de profils (`--config`), JSON :

```json
{"profiles": {
  "local": {
    "llm": {"base_url": "http://localhost:11434/v1", "model": "qwen2.5:1.5b"},
    "tts": {"base_url": "http://localhost:8000/v1", "model": "MODELE", "voice": "ff_siwis"}
  }
}}
```

En TOML : tables `[profiles.local.llm]`, `[profiles.local.tts]` avec les mêmes champs. Un champ qui ressemble à une clé (`api_key`, `token`, ...) est refusé : les clés ne vont jamais dans un fichier.

### Configuration courante

Sans option, le script lit la base (lignes `provider_config` et langue du profil de l'agent, qui choisit la voix TTS par défaut du preset ; SQLite ouvert en lecture seule, `mode=ro`, et seulement si le fichier existe et n'est pas vide : il n'en crée ni n'en modifie jamais), puis l'environnement, puis les défauts du preset, avec `core/providers/resolve.py`, donc exactement ce que verrait l'agent. Si la base est absente ou illisible, il le dit et continue avec l'environnement et la langue `fr`. Si les réglages de l'application sont invalides (par exemple en `APP_ENV=prod`), il liste les problèmes (noms de champs et messages, jamais les valeurs) et s'arrête avec le code 2. Un type non configuré (par exemple `LLM_MODEL` vide, ou pas de STT cloud choisi) est signalé en clair (« stt not configured (missing base_url, model) ») et sauté ; s'il ne reste rien à mesurer, le script s'arrête avec le code 2.

## Fournir les clés

Les clés viennent **uniquement** de variables d'environnement, jamais d'un argument ni d'un fichier :

- cible nommée `cloud` : `BENCH_CLOUD_LLM_API_KEY`, `BENCH_CLOUD_STT_API_KEY`, `BENCH_CLOUD_TTS_API_KEY`, ou `BENCH_CLOUD_API_KEY` pour une clé commune (la variable par type l'emporte). Le nom est en majuscules, `-` devient `_` ;
- configuration courante : `LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY` (aussi lues dans `.env`).

Un endpoint local (boucle locale, réseau privé, nom de service sans point, `.local`...) n'exige pas de clé. Pour un endpoint distant sans clé, le script avertit et envoie la requête sans en-tête `Authorization` (elle sera comptée en échec, typiquement `HTTP 401 Unauthorized`). Aucune clé n'est affichée, écrite dans le Markdown ou le JSON, ni conservée : les sorties ne contiennent que le nom d'hôte (et le port), le modèle et la voix. Une URL contenant des identifiants est refusée sans être répétée. Comme pour l'agent, une clé n'est jamais envoyée en `http://` vers un hôte non local (erreur, code 2) ; il faut https, une adresse privée ou un nom local. Le client HTTP ignore les variables `HTTP_PROXY`, `HTTPS_PROXY` et `ALL_PROXY` (`trust_env=False`, comme la route de test de l'admin) : la clé n'est jamais envoyée à un proxy et les temps ne mesurent pas son chemin. Dans un fichier `--config`, tout nom de champ qui ressemble à un secret (`key`, `token`, `secret`, `password`, `authorization`, `credential`, à n'importe quel niveau, quelle que soit la casse) est refusé, et `base_url`, `model`, `voice` doivent être du texte.

## Lire le tableau

Colonnes : une par cible. Lignes :

- **Endpoints** : hôte, modèle de chaque type.
- **LLM first token**, **LLM total** : délai jusqu'au premier fragment de texte du flux, et durée totale de la sonde (réponse de 8 tokens au plus). Un serveur qui ignore `stream` donne un total mais pas de premier token (`n/a`).
- **STT transcription time** : durée de la requête de transcription d'un échantillon synthétique.
- **TTS first byte**, **TTS total**, **TTS audio bytes** : premier octet audio, durée totale de la lecture, octets reçus (lecture plafonnée à 2 Mio). La durée audio n'est pas calculée : elle dépend du format et de la fréquence d'échantillonnage du serveur.
- **... success** : tours réussis sur tours mesurés (le tour de chauffe n'est pas compté). **Errors** : erreurs assainies, comptées par type (`llm: 2x HTTP 401 Unauthorized`, `timeout`, `connection failed`).
- **Estimate** : somme des médianes STT + premier token LLM + premier octet TTS, comparée à la **cible du brief** (1,5 s si au moins un endpoint n'est pas local, 3 s si tous le sont). C'est une **estimation**, pas une mesure d'appel.

Format des cellules, en millisecondes, selon le nombre d'échantillons réussis de la ligne : un seul → la valeur ; moins de 5 → `min / médiane / max` ; de 5 à 19 → `médiane (max x)` ; à partir de 20 → `médiane (p95 x)` (rang le plus proche). Sous 20 échantillons, un p95 n'est que le maximum, on l'appelle donc ainsi. Médiane d'un nombre pair d'échantillons : moyenne des deux valeurs centrales arrondie au demi supérieur. L'en-tête rappelle la date (UTC), les versions des outils, N, le délai et le caractère indicatif des chiffres. À mesures identiques, la sortie est identique (hors date).

## Limites

- **Chiffres indicatifs** : peu de tours, une machine, un moment. Ne pas en tirer de conclusion fine sans plus de tours (`--runs 20`) à plusieurs heures différentes.
- **Échantillon STT synthétique** : un ton de 0,5 s, pas de la parole. La transcription est vide ou sans sens ; seul le temps de traitement d'un fichier court est indicatif, il ne dit rien de la vitesse sur une vraie phrase.
- **Le réseau compte** : lancer le script depuis la machine qui héberge l'API (là où l'agent tournera), pas depuis un portable en Wi-Fi, sinon on mesure le trajet jusqu'à vous. Pour le local, mesurer sur la machine qui fait tourner les modèles ; le premier appel d'un modèle froid peut charger les poids (d'où le tour de chauffe exclu, qui peut malgré tout ne pas suffire sur CPU).
- **L'estimation n'est pas la latence de bout en bout** : elle ne contient ni la détection de fin de parole, ni le réseau côté appelant, ni le décodage et la lecture audio, ni la durée réelle d'un énoncé.
- **Ce n'est pas un benchmark de qualité** : rien sur la justesse de la transcription, la qualité de la voix ou la pertinence du LLM.
- Les tours sont exécutés l'un après l'autre (les sondes n'autorisent qu'un tour par type à la fois), jamais en parallèle.

## Sources

Documentation consultée le 2026-11-29 :

- httpx, délais (connexion, lecture par fragment, écriture, pool) : https://www.python-httpx.org/advanced/timeouts/
- httpx, réponses en flux (client asynchrone) : https://www.python-httpx.org/async/
- OpenAI, chat completions en flux (SSE) : https://platform.openai.com/docs/api-reference/chat/create
- OpenAI, synthèse vocale (`response_format` : `mp3`, `opus`, `aac`, `flac`, `wav`, `pcm`) : https://developers.openai.com/api/reference/resources/audio/subresources/speech/methods/create
- OpenAI, transcription (multipart, `model`, `file`, `response_format`) : https://platform.openai.com/docs/api-reference/audio/createTranscription
- OpenRouter, API compatible OpenAI (voir aussi `docs/providers.md`) : https://openrouter.ai/docs
- Brief du projet, sections 6 et 11 : `docs/spec/build-brief.md`.
