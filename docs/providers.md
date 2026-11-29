# Providers de modèles (LLM, STT, TTS)

Ce document décrit la couche `voicelab/core/providers` (ticket T-032). Elle ne dépend ni de FastAPI ni de Slack : l'API et le worker de l'agent l'importent tous les deux.

## Les trois couches

1. **Résolution** (`resolve.py`, `factory.resolve_all`). Pour chaque champ (`base_url`, `model`, `voice`), la valeur de la ligne `provider_config` gagne, sinon la variable d'environnement, sinon le défaut du preset (`PRESET_DEFAULTS`, dans `resolve.py`). Cette résolution unique (`resolve_provider`) sert à la fois à la vue d'administration (`effective` de `/v1/providers`) et à l'agent : les deux voient les mêmes valeurs. `LLM_BASE_URL` est vide par défaut (et dans `.env.example`) : l'URL du LLM vient du preset (`cloud-start` : OpenRouter, `local` : Ollama), et la variable ne sert qu'à surcharger. Sans cela, une variable remplie d'office l'emporterait sur le preset `local` et enverrait les prompts au cloud. La vue d'administration utilise la langue du profil de l'agent (`fr` à défaut) pour afficher la même voix par défaut que l'exécution. Une ligne absente vaut le preset `cloud-start` (valeur semée par défaut) ; une valeur de preset inconnue vaut `custom`. Une valeur vide compte comme absente. `voice` n'existe que pour le TTS. Rien n'est mis en cache : `resolve_all(session, settings, language)` relit les trois lignes à chaque appel (`populate_existing`), donc un `PUT /v1/providers/{kind}` est vu par l'appel suivant, même avec une session longue.
2. **Jeu résolu** (`ResolvedProviderSet`). Données pures et immuables : pour `llm`, `stt`, `tts`, `preset`, `base_url`, `model`, `voice` (TTS seulement), `language`, `has_key`. Aucune valeur de clé n'y figure. `to_dispatch_metadata()` le sérialise pour les métadonnées du dispatch (`LiveKitRoomManager.dispatch_agent` l'appelle, après `problems()` : un jeu non constructible n'est pas envoyé, voir [livekit-integration.md](livekit-integration.md)) ; `from_dispatch_metadata()` le relit côté agent avec une validation stricte (champs inconnus ou manquants, mauvais types, valeurs trop longues, langue inconnue, voix sur un autre type que `tts` : `ProviderBuildError`, sans écho des valeurs reçues).
3. **Construction** (`build_livekit_providers(resolved, settings, language=None)`). Crée `openai.LLM`, `openai.STT` et `openai.TTS` du plugin LiveKit. Les clés viennent uniquement de l'environnement du processus qui construit (`LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY`, via `Settings`). Un `base_url` ou `model` manquant, une URL non http(s), une voix TTS absente ou une clé absente pour un endpoint distant lèvent `ProviderBuildError` avec un message qui nomme le champ ou la variable, jamais une valeur. Les URL passent par `normalize_base_url` (http(s) seulement, pas d'identifiants, de requête ni de fragment, pas de caractères de contrôle) à la résolution et dans les métadonnées, et `preset` doit être un preset connu. Un endpoint local n'exige pas de clé : hôte `localhost` (point final accepté), `host.docker.internal`, IP littérale privée, de bouclage ou CGNAT `100.64.0.0/10` (Tailscale), nom de service sans point comme `ollama`, ou nom finissant par `.local`, `.internal`, `.lan`, `.home.arpa` ou `.localdomain`. Le plugin réclame une clé non vide : on lui passe alors le texte fixe `not-needed` (même idée que `with_ollama` du plugin). Tout le reste est non local : une IP publique, une adresse link-local (`169.254.x.x`, `fe80::`), une adresse 6to4 ou Teredo, ou un nom public exigent une clé, et une clé réelle n'est jamais envoyée en `http://` vers un endpoint non local (`ProviderBuildError`, dont le message indique les sorties : utiliser https, une adresse privée ou un nom à suffixe local). `normalize_base_url` refuse aussi les hôtes numériques non canoniques (`134744072`, `0x08080808`, `010.0.0.1`) et tout caractère de contrôle, de format (invisible, bidi) ou séparateur de ligne, vérification partagée avec l'admin pour `model` et `voice`.

Le flux : l'API appelle `resolve_all` au moment de créer l'appel, met `to_dispatch_metadata()` dans le dispatch ; le worker appelle `from_dispatch_metadata()` puis `build_livekit_providers(...)` avec ses propres variables d'environnement. `ResolvedProviderSet.problems()` permet à l'API de refuser tôt un appel dont la configuration est incomplète.

### Langue

La langue est normalisée (`strip`, minuscules) : `FR` et `fr` se comportent pareil côté admin et côté factory. Pour l'affichage de l'admin (et pour la route de test), une langue de profil non supportée retombe sur `fr` ; la factory, elle, lève `ProviderBuildError` seulement si l'appelant lui passe explicitement une langue non supportée.

`fr` par défaut, `en` supporté (`AgentLanguage`). La langue du profil de l'agent devient la langue STT (`language="fr"` ou `"en"`, code ISO 639-1) et sélectionne la voix TTS par défaut du preset quand ni la base ni `TTS_VOICE` n'en donnent une. Tout reste surchargeable : une voix saisie dans l'admin ou dans l'environnement l'emporte toujours. Une autre langue lève `ProviderBuildError`.

### Note de version : `LLM_BASE_URL`

`LLM_BASE_URL` est vide par défaut depuis ce ticket. Un ancien `.env` créé par `make env` contient encore `LLM_BASE_URL=https://openrouter.ai/api/v1` : avec le preset `local`, cette valeur de l'environnement l'emporterait sur Ollama et enverrait les prompts au cloud. La factory le détecte (`problems()` et `ProviderBuildError` : « preset is local but LLM_BASE_URL (environment) points to a non-local endpoint »), et `GET /v1/providers` renvoie un champ `warning`. Correction : vider `LLM_BASE_URL` dans `.env`, ou saisir l'URL dans l'admin.

## Presets

Les presets ne créent aucune branche de code : ce sont des valeurs par défaut dans le dictionnaire `PRESET_DEFAULTS` (`resolve.py`), appliquées en dernier recours.

| Preset | LLM | STT | TTS | Défauts dans le code |
| --- | --- | --- | --- | --- |
| `cloud-start` | OpenRouter, `https://openrouter.ai/api/v1`, modèle au choix (admin ou `LLM_MODEL`) | endpoint compatible OpenAI, cloud, **choix du propriétaire en attente** (OpenRouter en propose, voir plus bas) | idem | LLM `base_url` seulement |
| `local` | Ollama `http://ollama:11434/v1` | Speaches (faster-whisper) `http://speaches:8000/v1` | Speaches (Kokoro ou Piper) | **Provisoires**, marqués `PLACEHOLDER(T-061)` : noms de service, voix `ff_siwis` (fr) et `af_heart` (en) |
| `mixed` | au choix | au choix | au choix | aucun |
| `custom` | au choix | au choix | au choix | aucun |

Aucun modèle n'a de défaut dans le code : le modèle vient de l'admin ou de l'environnement (le ticket T-061 fixera les valeurs locales, T-060 mesurera sur le matériel du propriétaire).

## Objets LiveKit construits (vérifiés sur le paquet installé, livekit-agents 1.9.0)

| Objet | Arguments passés | Remarques |
| --- | --- | --- |
| `openai.LLM(model, base_url, api_key)` | les trois | Le plugin offre aussi `LLM.with_openrouter(...)` (en-têtes `HTTP-Referer`, `X-Title`, repli de modèles, préférences de routage) et `LLM.with_ollama(...)`. On utilise le constructeur de base pour que tous les endpoints passent par le même chemin ; `with_openrouter` pourra être ajouté plus tard si on veut le routage OpenRouter. |
| `openai.STT(model, base_url, api_key, language)` | les quatre | `use_realtime` vaut `False` pour les modèles autres que `gpt-realtime-whisper` et `gpt-live-transcribe` : le STT n'est donc pas en streaming (`capabilities.streaming=False`), et c'est `AgentSession` (T-033) qui doit lui fournir un VAD (Silero) pour découper la parole. |
| `openai.TTS(model, voice, base_url, api_key)` | les quatre | Pas de paramètre de langue côté TTS : la langue ne joue que sur le choix de la voix. Format de réponse par défaut `mp3`, décodé et rééchantillonné à 24 kHz. Le plugin envoie aussi `stream_format` (extension OpenAI), que les serveurs compatibles ignorent d'après sa documentation interne. |

Notes :

- **Appel d'outils.** Le LLM doit gérer l'appel d'outils (`end_call`, `get_current_time`) : choisir un modèle qui l'annonce (OpenRouter : filtre « tool use » ; Ollama : support de `tools` sur `/v1/chat/completions` d'après sa doc, `tool_choice` non supporté).
- **Délais.** Le plugin fixe des délais de lecture de 5 s (LLM, STT, TTS), qui peuvent être trop courts pour un modèle local sur CPU seul (premier token lent). `build_livekit_providers(..., llm_read_timeout_s=...)` permet de relever celui du LLM ; STT et TTS n'exposent pas de paramètre de délai dans le plugin 1.9.0 : à surveiller en T-060.
- **`gpt-transcribe` et `languages`.** Réglé dans le code du plugin installé (`stt.py`, `_transcription`) : le plugin lit `language` et, pour les modèles `gpt-transcribe` et `gpt-live-transcribe`, l'envoie lui-même sous la forme `languages` ; pour les autres modèles il envoie `language`. La factory n'a donc rien à adapter.

Aucun de ces points n'a été exercé contre un vrai serveur (voir la section « Non vérifié »).

## Ce qu'OpenRouter fournit (relevé en direct le 2026-11-29)

Le brief supposait qu'OpenRouter n'offrait que du LLM. Les listings et la documentation actuels disent autre chose :

- **LLM** : API compatible OpenAI sur `https://openrouter.ai/api/v1`.
- **STT** : `POST /api/v1/audio/transcriptions`. Corps JSON (`model`, `input_audio` en base64 ou URL, `language`) ou `multipart/form-data` « OpenAI-style » (`model`, `file`, `language`, `response_format` `json` ou `verbose_json`, 25 Mo au plus). La documentation écrit que les clients OpenAI, SDK officiels compris, fonctionnent en changeant l'URL de base. Listing lu avec `GET /api/v1/models?output_modalities=transcription` : 30 modèles, dont `openai/gpt-transcribe`, `openai/whisper-large-v3`, `openai/whisper-large-v3-turbo`, `openai/gpt-4o-transcribe`, `deepgram/nova-3`, `elevenlabs/scribe-v2`, `google/chirp-3`, `mistralai/voxtral-mini-transcribe-3-0`, `microsoft/mai-transcribe-2`. Le listing ne donne pas la liste des langues par modèle : le support du français est **à vérifier** modèle par modèle.
- **TTS** : `POST /api/v1/audio/speech` (`model`, `input`, `voice`, `response_format` `mp3` ou `pcm`, `pcm` par défaut ; `wav` seulement pour Gemini). La documentation écrit que ce point d'entrée est « fully compatible with the OpenAI SDK ». Listing lu avec `GET /api/v1/audio/speech/models` : 39 modèles, **aucun modèle OpenAI** ; fournisseurs présents : ElevenLabs, Deepgram, Google Gemini, Microsoft MAI-Voice, Mistral Voxtral, Hexgrad Kokoro, Qwen, Fish Audio, Speechify, etc. Les identifiants de voix dépendent du modèle.
- Voix françaises que le listing ou la description du modèle indiquent (à écouter avant tout choix) :

| Modèle TTS | Indication du listing | Voix françaises citées par le listing |
| --- | --- | --- |
| `mistralai/voxtral-mini-tts-2603` | voix `fr_*` dans l'énumération | `fr_marie_neutral`, `fr_marie_happy`, `fr_marie_sad`, ... |
| `microsoft/mai-voice-2.1-flash` | 23 langues | `fr-FR-Grant:MAI-Voice-2.1-Flash`, `fr-FR-Harper:...`, `fr-FR-Marc:...`, `fr-FR-Soleil:...` |
| `deepgram/aura-2` | multilingue | `aura-2-agathe-fr`, `aura-2-hector-fr` |
| `hexgrad/kokoro-82m` | description : le français fait partie des 8 langues | `ff_siwis` |
| `elevenlabs/eleven-flash-v2.5` | description : 32 langues, faible latence | non listée : français **à vérifier** |
| `qwen/qwen3-tts-1.7b` | description : le français fait partie des 10 langues | aucune voix `fr` dans l'énumération : **à vérifier** |

Latences, prix et qualité du français : **à vérifier** (aucune mesure, aucun appel réel). Les formats annoncés (`mp3`, `pcm`) incluent `mp3`, que le plugin demande. Que les requêtes exactes du plugin LiveKit (`stream_format` en plus pour le TTS, multipart pour le STT) soient acceptées par OpenRouter est également **à vérifier** : la documentation l'affirme, rien ne l'a été exercé.

## Décision ouverte pour le propriétaire : STT et TTS cloud de la V1

T-000 n'est pas terminé : la factory ne choisit rien, et T-033 (worker de l'agent) et T-060 (modèles locaux) dépendent de la réponse du propriétaire. Trois options, avec leurs réserves (modèles et `base_url` à saisir dans l'admin ou dans `.env`) :

| Option | `base_url` | STT (`model`) | TTS (`model`, voix) | Réserves |
| --- | --- | --- | --- | --- |
| OpenRouter (une seule clé avec le LLM) | `https://openrouter.ai/api/v1` | `openai/whisper-large-v3-turbo`, `openai/gpt-transcribe` ou `deepgram/nova-3` (français **à vérifier**) | `mistralai/voxtral-mini-tts-2603` avec `fr_marie_neutral`, ou `microsoft/mai-voice-2.1-flash` avec `fr-FR-Marc:MAI-Voice-2.1-Flash` (voir tableau ci-dessus) | Compatibilité SDK affirmée par la documentation, jamais exercée ; latence et qualité du français à vérifier ; `STT_API_KEY` et `TTS_API_KEY` identiques à `LLM_API_KEY`. |
| OpenAI | `https://api.openai.com/v1` | `gpt-transcribe` recommandé ; `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe` annoncés comme dépréciés (arrêt le 2027-02-26) | `gpt-4o-mini-tts` ; 13 voix (`alloy`, `ash`, `coral`, `marin`, `cedar`...) | `tts-1`, `tts-1-hd` et `gpt-4o-mini-tts` annoncés comme dépréciés (arrêt le 2027-01-06) : option à court terme. Voix optimisées pour l'anglais, français géré. |
| Groq (STT seulement) | `https://api.groq.com/openai/v1` | `whisper-large-v3-turbo` (environ 0,04 USD/h), `whisper-large-v3` | Aucun TTS français : seuls `canopylabs/orpheus-v1-english` et `canopylabs/orpheus-arabic-saudi` | À combiner avec un autre TTS (profil `mixed`). |

Le propriétaire doit choisir (et fournir la clé correspondante dans `.env`). La question est dans [decisions.md](decisions.md). Rien n'est codé par défaut pour le STT et le TTS du preset `cloud-start`.

## Non vérifié sans vrai endpoint

- Aucun appel réseau n'a été fait : les tests construisent les objets avec de fausses clés et lisent leurs attributs (`model`, `_opts`, client `base_url` et `api_key`).
- Compatibilité réelle d'OpenRouter, d'OpenAI, de Speaches et de Kokoro avec les requêtes exactes du plugin (`stream_format`, multipart).
- Latence (objectifs : 1,5 s en `cloud-start`, 3 s en `local`), à mesurer avec `scripts/bench_latency.py`.

## Sources

Documentation lue pour ce ticket :

- LiveKit Agents, modèles : https://docs.livekit.io/agents/models/
- LiveKit Agents, LLM OpenRouter : https://docs.livekit.io/agents/models/llm/openrouter/
- LiveKit Agents, STT OpenAI : https://docs.livekit.io/agents/models/stt/openai/
- LiveKit Agents, TTS OpenAI : https://docs.livekit.io/agents/models/tts/openai/
- Code source du plugin installé : `livekit-plugins-openai` 1.9.0 (`llm.py`, `stt.py`, `tts.py`), signatures vérifiées par introspection.
- OpenRouter, vue d'ensemble de l'API : https://openrouter.ai/docs/api-reference/overview
- OpenRouter, audio : https://openrouter.ai/docs/guides/overview/multimodal/audio
- OpenRouter, transcription : https://openrouter.ai/docs/api/api-reference/stt/create-transcription.md
- OpenRouter, synthèse vocale : https://openrouter.ai/docs/api/api-reference/tts/create-speech
- OpenRouter, annonce des API audio : https://openrouter.ai/blog/announcements/announcing-audio-apis/
- OpenRouter, guide STT : https://openrouter.ai/docs/guides/overview/multimodal/stt
- OpenRouter, guide TTS : https://openrouter.ai/docs/guides/overview/multimodal/tts
- OpenRouter, listing des modèles de synthèse vocale (lu le 2026-11-29) : https://openrouter.ai/api/v1/audio/speech/models
- OpenRouter, listing des modèles de transcription (lu le 2026-11-29) : https://openrouter.ai/api/v1/models?output_modalities=transcription
- OpenAI, synthèse vocale : https://developers.openai.com/api/docs/guides/text-to-speech
- OpenAI, transcription : https://developers.openai.com/api/docs/guides/speech-to-text
- Groq, STT : https://console.groq.com/docs/speech-to-text
- Groq, TTS : https://console.groq.com/docs/text-to-speech
- Ollama, compatibilité OpenAI : https://docs.ollama.com/api/openai-compatibility
- Speaches : https://speaches.ai/

## Remarque sur `uv.lock`

Le champ `revision` de `backend/uv.lock` (5 ou 3) change selon la version de `uv` qui régénère le fichier. Ce ticket garde `revision = 5` (celle de `main`) ; ne pas modifier la CI ici. Une version de `uv` commune à la CI et aux développeurs reste à fixer dans un ticket à part.
