# Providers de modèles (LLM, STT, TTS)

Ce document décrit la couche `voicelab/core/providers` (ticket T-032). Elle ne dépend ni de FastAPI ni de Slack : l'API et le worker de l'agent l'importent tous les deux.

## Les trois couches

1. **Résolution** (`resolve.py`, `factory.resolve_all`). Pour chaque champ (`base_url`, `model`, `voice`), la valeur de la ligne `provider_config` gagne, sinon la variable d'environnement, sinon le défaut du preset (`PRESET_DEFAULTS`). Une valeur vide compte comme absente. `voice` n'existe que pour le TTS. Rien n'est mis en cache : `resolve_all(session, settings, language)` relit les trois lignes à chaque appel (`populate_existing`), donc un `PUT /v1/providers/{kind}` est vu par l'appel suivant, même avec une session longue.
2. **Jeu résolu** (`ResolvedProviderSet`). Données pures et immuables : pour `llm`, `stt`, `tts`, `preset`, `base_url`, `model`, `voice` (TTS seulement), `language`, `has_key`. Aucune valeur de clé n'y figure. `to_dispatch_metadata()` le sérialise pour les métadonnées du dispatch (T-039 l'appelle) ; `from_dispatch_metadata()` le relit côté agent avec une validation stricte (champs inconnus ou manquants, mauvais types, valeurs trop longues, langue inconnue, voix sur un autre type que `tts` : `ProviderBuildError`, sans écho des valeurs reçues).
3. **Construction** (`build_livekit_providers(resolved, settings, language=None)`). Crée `openai.LLM`, `openai.STT` et `openai.TTS` du plugin LiveKit. Les clés viennent uniquement de l'environnement du processus qui construit (`LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY`, via `Settings`). Un `base_url` ou `model` manquant, une URL non http(s), une voix TTS absente ou une clé absente pour un endpoint distant lèvent `ProviderBuildError` avec un message qui nomme le champ ou la variable, jamais une valeur. Un endpoint local (hôte `localhost`, IP privée ou nom de service sans point comme `ollama`) n'exige pas de clé : le plugin en réclame une non vide, on lui passe alors le texte fixe `not-needed` (même idée que `with_ollama` du plugin).

Le flux : l'API appelle `resolve_all` au moment de créer l'appel, met `to_dispatch_metadata()` dans le dispatch ; le worker appelle `from_dispatch_metadata()` puis `build_livekit_providers(...)` avec ses propres variables d'environnement. `ResolvedProviderSet.problems()` permet à l'API de refuser tôt un appel dont la configuration est incomplète.

### Langue

`fr` par défaut, `en` supporté (`AgentLanguage`). La langue du profil de l'agent devient la langue STT (`language="fr"` ou `"en"`, code ISO 639-1) et sélectionne la voix TTS par défaut du preset quand ni la base ni `TTS_VOICE` n'en donnent une. Tout reste surchargeable : une voix saisie dans l'admin ou dans l'environnement l'emporte toujours. Une autre langue lève `ProviderBuildError`.

## Presets

Les presets ne créent aucune branche de code : ce sont des valeurs par défaut dans le dictionnaire `PRESET_DEFAULTS` (`factory.py`), appliquées en dernier recours.

| Preset | LLM | STT | TTS | Défauts dans le code |
| --- | --- | --- | --- | --- |
| `cloud-start` | OpenRouter, `https://openrouter.ai/api/v1`, modèle au choix (admin ou `LLM_MODEL`) | endpoint compatible OpenAI, cloud, **choix du propriétaire en attente** | idem | LLM `base_url` ; voix `alloy` (fr et en) |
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

Aucun de ces points n'a été exercé contre un vrai serveur (voir la section « Non vérifié »).

## Ce qu'OpenRouter fournit (vérifié le 2026-11-29)

Le brief supposait qu'OpenRouter n'offrait que du LLM. La documentation actuelle dit autre chose :

- **LLM** : oui, API compatible OpenAI sur `https://openrouter.ai/api/v1`.
- **STT** : `POST /api/v1/audio/transcriptions`. Corps JSON (`model`, `input_audio` en base64 ou URL, `language` optionnel) **ou** `multipart/form-data` « OpenAI-style » (`model`, `file`). Modèles cités : `openai/whisper-large-v3`, GPT-4o Transcribe, GPT-4o Mini Transcribe, Google Chirp 3 ; liste via `GET /api/v1/models?output_modalities=transcription`.
- **TTS** : `POST /api/v1/audio/speech` (`model`, `input`, `voice`, `response_format` `mp3` ou `pcm` ou `wav`, `pcm` par défaut). Modèles cités : `openai/gpt-4o-mini-tts-2025-12-15`, Gemini Flash TTS, `mistralai/voxtral-mini-tts-2603` ; modèles et voix via `GET /api/v1/audio/speech/models`. Les voix dépendent du modèle.
- La doc décrit l'API comme « OpenAI-compatible with additional OpenRouter features » mais **ne garantit pas** la compatibilité avec le SDK OpenAI pour ces deux endpoints (le blog d'annonce n'en parle pas). Le plugin LiveKit utilise ce SDK : STT en multipart, TTS en JSON avec `stream_format` en plus.
- La couverture de fournisseurs et de voix est annoncée comme limitée pour l'instant.

Conséquence : une même clé OpenRouter pourrait servir aux trois, mais ce n'est pas démontré tant qu'un appel réel n'a pas été fait avec le plugin.

## Décision ouverte pour le propriétaire : STT et TTS cloud de la V1

T-000 n'est pas terminé : la factory ne choisit rien. Trois options vérifiées dans leur documentation (modèles et `base_url` à saisir dans l'admin ou dans `.env`) :

| Option | `base_url` | STT (`model`) | TTS (`model`, voix) | Réserves |
| --- | --- | --- | --- | --- |
| OpenRouter (une seule clé avec le LLM) | `https://openrouter.ai/api/v1` | `openai/whisper-large-v3` | `openai/gpt-4o-mini-tts-2025-12-15` ou `mistralai/voxtral-mini-tts-2603` ; voix selon le modèle | Compatibilité SDK OpenAI non garantie par la doc ; couverture limitée ; aucun test réel fait. Clés `STT_API_KEY` et `TTS_API_KEY` identiques à `LLM_API_KEY`. |
| OpenAI | `https://api.openai.com/v1` | `gpt-transcribe` recommandé (nouveau) ; `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe` annoncés comme dépréciés, arrêt le 2027-02-26 | `gpt-4o-mini-tts` ; 13 voix (`alloy`, `ash`, `coral`, `marin`, `cedar`...) | `tts-1`, `tts-1-hd` et `gpt-4o-mini-tts` annoncés comme dépréciés, arrêt le 2027-01-06 : option à court terme. Voix optimisées pour l'anglais, le français est géré. `gpt-transcribe` utilise `languages` au lieu de `language` : à vérifier avec le plugin 1.9. |
| Groq (STT seulement) | `https://api.groq.com/openai/v1` | `whisper-large-v3-turbo` (environ 0,04 USD/h), `whisper-large-v3` | Aucun TTS français : seuls `canopylabs/orpheus-v1-english` et `canopylabs/orpheus-arabic-saudi` | À combiner avec un autre TTS (profil `mixed`). |

Le propriétaire doit choisir (et fournir la clé correspondante dans `.env`). La question est ajoutée dans [decisions.md](decisions.md).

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
- OpenAI, synthèse vocale : https://developers.openai.com/api/docs/guides/text-to-speech
- OpenAI, transcription : https://developers.openai.com/api/docs/guides/speech-to-text
- Groq, STT : https://console.groq.com/docs/speech-to-text
- Groq, TTS : https://console.groq.com/docs/text-to-speech
- Ollama, compatibilité OpenAI : https://docs.ollama.com/api/openai-compatibility
- Speaches : https://speaches.ai/
