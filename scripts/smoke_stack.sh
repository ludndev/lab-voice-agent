#!/usr/bin/env bash
# Smoke test of the compose stack (make smoke): start, check, always stop the stack.
# Needs a running Docker daemon and a .env file. COMPOSE overrides the compose command.
set -euo pipefail
cd "$(dirname "$0")/.."
COMPOSE="${COMPOSE:-docker compose -f deploy/docker-compose.yml --env-file .env}"
[ -f .env ] || { echo "ERROR: .env is missing (run 'make env')" >&2; exit 1; }
ADDR="${API_PUBLISH_ADDR:-127.0.0.1}"
PORT="${API_PUBLISH_PORT:-8000}"
API="http://${ADDR}:${PORT}"

finish() {
  status=$?
  if [ "$status" -ne 0 ]; then $COMPOSE logs --no-color --tail=60 || true; fi
  $COMPOSE down --timeout 30 || true
  exit "$status"
}
trap finish EXIT

# SMOKE_UP_FLAGS="--no-build" reuses images already built (offline or CI with pre-built images).
# shellcheck disable=SC2086 # the flags are meant to be split
$COMPOSE up -d ${SMOKE_UP_FLAGS:---build} --wait --wait-timeout 600

check() { # check <label> <url> [expected body fragment]
  body=$(curl -fsS --noproxy '*' --max-time 10 "$2") || { echo "FAIL $1 ($2)"; return 1; }
  if [ -n "${3:-}" ] && ! grep -q "$3" <<<"$body"; then echo "FAIL $1: unexpected body"; return 1; fi
  echo "ok   $1"
}
check "api /healthz" "$API/healthz" '"ok"'
check "api /readyz (database and livekit)" "$API/readyz" '"ready"'
check "api /admin/ (static admin)" "$API/admin/" '<'
check "api /join/ (static join page)" "$API/join/" '<'
check "livekit health" "http://127.0.0.1:7880/"
if $COMPOSE logs --no-color agent | grep -q 'registered worker'; then
  echo "ok   agent registered with livekit"
else
  echo "FAIL agent did not log 'registered worker'"
  exit 1
fi
echo "smoke test passed"
