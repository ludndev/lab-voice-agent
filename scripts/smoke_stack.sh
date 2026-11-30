#!/usr/bin/env bash
# Isolated smoke test of the compose stack (make smoke).
#
# It never touches a running stack: own compose project (voicelab-smoke, so its own containers,
# network and volume), own environment file (built from .env.example, not from the user's .env
# or shell variables) and free random host ports. Whatever happens (failure, Ctrl-C), it removes
# ONLY its own project, volume included.
#
# SMOKE_UP_FLAGS="--no-build" reuses images that are already built (CI builds them first).
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT=voicelab-smoke
ENV_FILE=$(mktemp)

# The user's shell must not leak into the interpolation of the compose file: drop every variable
# the example defines (compose gives the process environment priority over --env-file).
while read -r name; do unset "$name"; done < <(grep -oE '^#?[[:space:]]*[A-Z][A-Z0-9_]*=' .env.example | tr -d '# =')
unset DOCKER_DATABASE_URL

free_port() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }
API_PORT=$(free_port)
SIGNAL_PORT=$(free_port)
TCP_PORT=$(free_port)
UDP_PORT=$(free_port)
{
  grep -vE '^(API_PUBLISH_|LIVEKIT_HOST_PORT_|DOCKER_DATABASE_URL|PUBLIC_BASE_URL|LIVEKIT_PUBLIC_URL|LLM_|STT_|TTS_)' .env.example | grep -E '^[A-Z]'
  echo "PUBLIC_BASE_URL=http://127.0.0.1:$API_PORT"
  echo "LIVEKIT_PUBLIC_URL=ws://127.0.0.1:$SIGNAL_PORT"
  # Placeholder providers: enough for the agent to build its session (nothing is called).
  for kind in LLM STT TTS; do
    echo "${kind}_BASE_URL=http://127.0.0.1:9/v1"
    echo "${kind}_API_KEY=smoke"
    echo "${kind}_MODEL=smoke"
  done
  echo "TTS_VOICE=smoke"
  echo "API_PUBLISH_ADDR=127.0.0.1"
  echo "API_PUBLISH_PORT=$API_PORT"
  echo "LIVEKIT_HOST_PORT_SIGNAL=$SIGNAL_PORT"
  echo "LIVEKIT_HOST_PORT_TCP=$TCP_PORT"
  echo "LIVEKIT_HOST_PORT_UDP=$UDP_PORT"
} >"$ENV_FILE"

compose() { docker compose -p "$PROJECT" -f deploy/docker-compose.yml --env-file "$ENV_FILE" "$@"; }

finish() {
  status=$?
  trap - EXIT INT TERM
  if [ "$status" -ne 0 ]; then compose logs --no-color --tail=60 || true; fi
  compose down --volumes --timeout 30 || true
  rm -f "$ENV_FILE"
  exit "$status"
}
trap finish EXIT
trap 'exit 130' INT TERM

API="http://127.0.0.1:${API_PORT}"
# shellcheck disable=SC2086 # the flags are meant to be split
compose up -d ${SMOKE_UP_FLAGS:---build} --wait --wait-timeout 600

check() { # check <label> <url> [expected body fragment]
  body=$(curl -fsS --noproxy '*' --max-time 10 "$2") || { echo "FAIL $1 ($2)"; return 1; }
  if [ -n "${3:-}" ] && ! grep -q "$3" <<<"$body"; then echo "FAIL $1: unexpected body"; return 1; fi
  echo "ok   $1"
}
check "api /healthz" "$API/healthz" '"ok"'
check "api /readyz (database and livekit)" "$API/readyz" '"ready"'
check "api /admin/ (static admin)" "$API/admin/" '<'
check "api /join/ (static join page)" "$API/join/" '<'
check "livekit health" "http://127.0.0.1:${SIGNAL_PORT}/"
if compose logs --no-color agent | grep -q 'registered worker'; then
  echo "ok   agent registered with livekit"
else
  echo "FAIL agent did not log 'registered worker'"
  exit 1
fi
# Web-channel call with a real LiveKit participant (needs uv and the backend environment).
# SMOKE_CALL=0 skips it; by default it runs when uv is installed.
if [ "${SMOKE_CALL:-auto}" != 0 ] && command -v uv >/dev/null 2>&1; then
  uv --directory backend sync --frozen --quiet
  NO_PROXY="127.0.0.1,localhost" no_proxy="127.0.0.1,localhost" \
    uv --directory backend run python ../scripts/smoke_call.py \
    --api-url "$API" --admin-key "$(grep '^ADMIN_API_KEY=' "$ENV_FILE" | cut -d= -f2-)" \
    --livekit-http-url "http://127.0.0.1:${SIGNAL_PORT}" \
    --livekit-key "$(grep '^LIVEKIT_API_KEY=' "$ENV_FILE" | cut -d= -f2-)" \
    --livekit-secret "$(grep '^LIVEKIT_API_SECRET=' "$ENV_FILE" | cut -d= -f2-)"
else
  echo "skip call smoke test (SMOKE_CALL=0 or uv not installed)"
fi
echo "smoke test passed (project $PROJECT, removed on exit)"
