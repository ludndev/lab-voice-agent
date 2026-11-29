# Grille de relecture adversariale

Le relecteur reçoit le diff, le ticket et la section du cahier des charges concernée. Il n'a pas le raisonnement de l'auteur et cherche à casser la modification. Procédure complète : [`docs/contributing.md`](contributing.md).

Gravité : **high** et **medium** bloquent le merge ; **low** devient un ticket de suivi `.project/backlog/F-xxx-slug.md`. Le verdict (`APPROVE` ou `CHANGES_REQUESTED`) est posté en commentaire de la PR.

## À attaquer

1. **Exactitude** : cas limites, erreurs non gérées, concurrence, comportement en cas d'échec réseau, ressources non libérées.
2. **Sécurité** :
   - aucun secret dans le dépôt, les logs, les messages d'erreur ;
   - jamais de jeton, de clé ni de transcription dans les logs ;
   - TLS et vérification des signatures jamais désactivés, même pour un test ;
   - entrées externes validées.
3. **Conformité aux API** : le code suit la documentation officielle actuelle (Slack Calls API, LiveKit Agents, scalar-fastapi, OpenRouter, Ollama, export statique Next.js). Les URL consultées sont notées dans `docs/`.
4. **Tests** : chaque comportement nouveau ou corrigé est testé, y compris les cas d'erreur ; pas de test qui passe sans rien vérifier ; pas de dépendance au réseau réel.
5. **Écart de spécification** : comparer au cahier des charges et au ticket (périmètre, critères d'acceptation) ; signaler tout ajout ou omission.
6. **`openapi.json`** à jour (`make openapi-check`) ; `schema.d.ts` et `uv.lock` régénérés, jamais fusionnés à la main.
7. **Principes du cahier des charges (§12)** : rester minimal (pas d'abstraction spéculative) ; tout changement de pile ou de périmètre est validé avec l'utilisateur avant d'être fait ; les clés de join sont à usage unique et expirent en 5 minutes ; les tokens LiveKit sont de courte durée ; les transcriptions sont des données personnelles (rétention configurable, suppression possible) ; les signatures Slack et LiveKit sont toujours vérifiées.
8. **Français** : interface et documentation destinées aux utilisateurs en français ; code, identifiants et commits en anglais.
9. **Dépendances** : versions épinglées (`uv.lock`, `pnpm-lock.yaml`), ajout justifié, pas de dépendance inutile.
10. **Taille** : PR centrée sur un ticket, relisible ; ce qui dépasse le périmètre est séparé.
11. **CI** : `ci-ok` vert.
