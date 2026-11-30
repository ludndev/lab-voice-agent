# CI et protection de la branche `main`

Le workflow `.github/workflows/ci.yml` s'exécute sur chaque pull request et sur chaque push vers `main`.

| Job | Rôle |
| --- | --- |
| `changes` | Détecte les dossiers modifiés (`dorny/paths-filter`). |
| `hygiene` | `pre-commit` sur tous les fichiers : hygiène, ruff, gitleaks, pyright. |
| `backend` | `make lint-backend typecheck test openapi-check` (`openapi-check` exécute `scripts/export_openapi.py --check` et échoue si `openapi.json` est périmé, voir [api-docs.md](api-docs.md)). |
| `admin` | `pnpm lint`, `typecheck`, `gen:api` sans diff, `test` (vitest), `build` (ignoré si `admin/package.json` est absent). |
| `docker` | `docker compose config`, hadolint, construction des images `api` et `agent`, `scripts/check_images.sh` (non root, contenu, démarrage), puis `scripts/smoke_stack.sh` (pile complète) ; voir [docker.md](docker.md). |
| `ci-ok` | Job agrégateur, toujours exécuté : échoue si un job a échoué ou été annulé. |

Les jobs sont ignorés au niveau du job (condition `if:`), jamais par un filtre de chemins du workflow, pour que `ci-ok` rapporte toujours un statut.

## Protection de `main` (action manuelle, une seule fois)

Dans GitHub : Settings, Branches, Add branch protection rule pour `main`.

- Require a pull request before merging, avec **0 approbation requise** (l'auteur, les relecteurs et le merge passent par la même identité GitHub).
- Require status checks to pass : ajouter **uniquement** `ci-ok`.
- Require linear history, Do not allow force pushes.
- Dans Settings, General, Pull Requests : désactiver « Allow merge commits » et « Allow rebase merging », ne garder que « Allow squash merging » (la règle squash uniquement n'est pas appliquée autrement).
- Cocher aussi « Do not allow bypassing the above settings » : sans cela un administrateur peut merger sans `ci-ok` vert.
- `ci-ok` n'apparaît dans la liste des checks qu'après avoir tourné au moins une fois (après le premier merge de ce workflow).

Un secret qui a fui dans l'historique git fait échouer toutes les PR suivantes tant qu'il n'a pas été révoqué (rotation) et ajouté à `.gitleaksignore`.

La relecture adversariale reste obligatoire : son verdict APPROVE est posté en commentaire de la PR avant chaque merge.

## Détail technique

- Le hook gitleaks de pre-commit n'analyse que les fichiers indexés (`--staged`) : avec `--all-files` il ne scanne rien. Le job `hygiene` exécute donc en plus `gitleaks-full` (étape manuelle, `gitleaks git`), qui parcourt tout l'historique.
- Le job `backend` n'utilise que des cibles backend (`install-backend`, `lint-backend`) ; l'admin a son propre job avec Node et pnpm.
- `dependabot.yml` met à jour les actions GitHub et les dépendances uv chaque semaine.

## Documentation consultée

- dorny/paths-filter : https://github.com/dorny/paths-filter
- Contexte `needs` et `toJSON` : https://docs.github.com/actions/learn-github-actions/contexts#needs-context
- Protection de branche : https://docs.github.com/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches
- Hooks gitleaks : https://github.com/gitleaks/gitleaks#pre-commit
- astral-sh/setup-uv : https://github.com/astral-sh/setup-uv
- pnpm/action-setup : https://github.com/pnpm/action-setup
