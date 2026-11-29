# Guide de contribution

Ce guide décrit comment une modification arrive sur `main`. Le plan et les règles de travail complètes sont dans `.project/README.md` ; le détail de la CI est dans [`docs/ci.md`](ci.md) et la grille de relecture dans [`docs/review-checklist.md`](review-checklist.md).

## Branches

- Rien n'est poussé directement sur `main` : tout passe par une pull request.
- Une branche par ticket, créée depuis le dernier `main` après le merge de ses dépendances (pas de PR empilées).
- `feat/t-xxx-slug` pour les tickets de type `pr`, par exemple `feat/t-004-pr-workflow`.
- `docs/t-xxx-slug` pour les PR de preuves des tickets de type `manual`.

## Commits

Conventional commits, en anglais : `feat:`, `fix:`, `docs:`, `chore:`, `test:`, `refactor:`, `ci:`.

```
docs: add PR template, contributing guide and review checklist
```

Le code, les identifiants et les messages de commit sont en anglais ; la documentation destinée aux utilisateurs est en français.

## Vérifier en local

```
make install   # dépendances backend (uv) et admin (pnpm)
make hooks     # installe les hooks pre-commit (une seule fois)
make check     # lint, typecheck, tests, openapi-check : ce que fait la CI
```

`make pre-commit` exécute tous les hooks sur tous les fichiers. Ne jamais commiter de secret : le hook gitleaks bloque les fuites.

## Boucle de relecture des PR (obligatoire avant chaque merge)

1. Ouvrir la PR avec le modèle `.github/pull_request_template.md`. La CI doit tourner.
2. Lancer un *relecteur adversarial* : un agent neuf, sans contexte, qui reçoit le diff, le ticket et la section pertinente du cahier des charges (pour détecter les écarts de spécification), jamais le raisonnement de l'auteur. Il cherche à casser la modification : exactitude, sécurité, conformité à la documentation des API, trous de tests. Sa grille est dans [`docs/review-checklist.md`](review-checklist.md).
3. Le verdict est posté en commentaire de la PR (traçable) : `APPROVE` ou `CHANGES_REQUESTED`. Seuls les constats **high** et **medium** bloquent ; les constats **low** deviennent des tickets de suivi dans `.project/backlog/F-xxx-slug.md`. L'auteur peut contester un constat avec des preuves ; après 2 tours de désaccord sur le même constat, l'utilisateur tranche.
4. Sur `CHANGES_REQUESTED` : corriger, pousser, lancer un **nouveau** relecteur. Après un rebase qui change du code (pas seulement `uv.lock`, `openapi.json` ou `schema.d.ts` régénérés), relire à nouveau. Après 5 tours sans APPROVE, s'arrêter et en rendre compte à l'utilisateur.
5. Merger en **squash** uniquement quand le dernier verdict est APPROVE et que la CI est verte. Supprimer ensuite la branche.

## Règles de merge

- Squash uniquement, historique linéaire, pas de force-push.
- Le check `ci-ok` est le seul check requis (voir [`docs/ci.md`](ci.md)).
- 0 approbation GitHub requise (l'auteur, les relecteurs et la personne qui merge partagent une même identité GitHub) : la barrière de relecture est le commentaire de verdict APPROVE.
- Le verdict est posté en commentaire de la PR avant le merge.

## Fichiers sensibles aux conflits

`openapi.json`, `admin/src/api/schema.d.ts` et `uv.lock` ne sont jamais fusionnés à la main : après un rebase, les régénérer (`make openapi`, `make gen-api`, `uv lock`). Une PR à la fois dans cette zone. Les routeurs de l'API sont déclarés dans un seul fichier de registre (`voicelab/api/registry.py`) : un ticket y ajoute une ligne et ne modifie pas `main.py`. Une fois le client TypeScript en place (T-035), toute PR qui change une route backend régénère aussi `admin/src/api/schema.d.ts`.

## Statut des tickets

`todo` et `done` sont dans le fichier du ticket, mis à jour par la PR qui le livre. `in-progress` et `in-review` se déduisent de l'état de la branche et de la PR.
