# CI et protection de la branche `main`

Le workflow `.github/workflows/ci.yml` s'exécute sur chaque pull request et sur chaque push vers `main`.

| Job | Rôle |
| --- | --- |
| `changes` | Détecte les dossiers modifiés (`dorny/paths-filter`). |
| `hygiene` | `pre-commit` sur tous les fichiers : hygiène, ruff, gitleaks, pyright. |
| `backend` | `make lint typecheck test openapi-check`. |
| `admin` | `pnpm lint`, `typecheck`, `gen:api` sans diff, `build` (ignoré tant que `admin/` n'existe pas). |
| `docker` | `docker compose config` puis `build` (ignoré tant que `deploy/docker-compose.yml` n'existe pas). |
| `ci-ok` | Job agrégateur, toujours exécuté : échoue si un job a échoué ou été annulé. |

Les jobs sont ignorés au niveau du job (condition `if:`), jamais par un filtre de chemins du workflow, pour que `ci-ok` rapporte toujours un statut.

## Protection de `main` (action manuelle, une seule fois)

Dans GitHub : Settings, Branches, Add branch protection rule pour `main`.

- Require a pull request before merging, avec **0 approbation requise** (l'auteur, les relecteurs et le merge passent par la même identité GitHub).
- Require status checks to pass : ajouter **uniquement** `ci-ok`.
- Require linear history, Do not allow force pushes.

La relecture adversariale reste obligatoire : son verdict APPROVE est posté en commentaire de la PR avant chaque merge.
