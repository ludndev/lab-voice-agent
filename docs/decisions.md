# Décisions

Journal des réponses du propriétaire du dépôt aux questions de démarrage (ticket T-000). Aucun secret ici.

## 2026-11-29 : M2 et M3 avant le spike Slack

Question : « M2 (fondations) et M3 (cœur vocal), qui sont du travail hors ligne, peuvent-ils être construits avant l'exécution du spike Slack ? »

Réponse du propriétaire : **oui**.

Conséquence : T-020 et la suite de M2 et M3 démarrent sans attendre T-012. La porte entre milestones reste en vigueur : un NON aux questions 1 ou 2 du spike arrête tout le travail restant.

## Questions encore ouvertes (T-000 reste à faire)

T-000 n'est pas terminé. Restent sans réponse :

- Espace de travail Slack de test.
- Clé OpenRouter et modèle LLM à utiliser.
- Option d'accès HTTPS public (tunnel ou serveur derrière Traefik).
- Fournisseur STT et TTS cloud de la V1 (T-032) : OpenRouter (une seule clé, compatibilité du plugin LiveKit non démontrée), OpenAI (modèles annoncés dépréciés en 2027) ou Groq pour le STT avec un autre TTS. Options détaillées dans [providers.md](providers.md). Aucun défaut n'est codé tant que le propriétaire n'a pas choisi.
