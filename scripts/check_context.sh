#!/usr/bin/env bash
# Proves that .dockerignore keeps secrets out of the build context of the images.
# It plants decoy files (admin/.env.local, backend/.env, a key file...), lists what a build
# context really contains (a throwaway scratch build that copies the context and exports it),
# and fails when a decoy, a .env* file or .git is in it. Decoys are always removed.
set -euo pipefail
cd "$(dirname "$0")/.."

decoys=(admin/.env.local backend/.env backend/src/decoy.pem admin/decoy.key)
for f in "${decoys[@]}"; do
  [ ! -e "$f" ] || { echo "ERROR: $f already exists, refusing to overwrite it" >&2; exit 2; }
done
out=$(mktemp -d)
# shellcheck disable=SC2329 # invoked by the trap
cleanup() {
  trap - EXIT INT TERM
  rm -f "${decoys[@]}"
  rm -rf "$out"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

for f in "${decoys[@]}"; do echo "NEXT_PUBLIC_DECOY=not-a-real-value" >"$f"; done

printf 'FROM scratch\nCOPY . /ctx\n' | docker build -q -f - --output "type=local,dest=$out" . >/dev/null

fail=0
for f in "${decoys[@]}"; do
  if [ -e "$out/ctx/$f" ]; then echo "FAIL $f is in the build context"; fail=1; fi
done
leaks=$(find "$out/ctx" \( -name ".env" -o -name ".env.*" -o -name ".git" -o -name "*.pem" -o -name "*.key" -o -name "id_*" \) -print)
if [ -n "$leaks" ]; then echo "FAIL secrets or history in the build context:"; echo "$leaks"; fail=1; fi
# Sanity: the context is not empty (the sources are there).
[ -f "$out/ctx/backend/pyproject.toml" ] && [ -f "$out/ctx/admin/package.json" ] || { echo "FAIL the context misses the sources"; fail=1; }
[ "$fail" -eq 0 ] && echo "ok   build context excludes .env*, key files and .git (decoys planted and not copied)"
exit "$fail"
