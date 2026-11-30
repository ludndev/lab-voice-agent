#!/usr/bin/env bash
# Checks the built images (CI "docker" job, or locally after `make build`).
#   API_IMAGE=voicelab-api:dev AGENT_IMAGE=voicelab-agent:dev bash scripts/check_images.sh
# Reads only its own variables (API_IMAGE, AGENT_IMAGE), never the user's .env.
# Each failed check prints FAIL and the script exits non-zero at the end.
set -uo pipefail
API_IMAGE="${API_IMAGE:-voicelab-api:dev}"
AGENT_IMAGE="${AGENT_IMAGE:-voicelab-agent:dev}"
fail=0
cid=""

# Always remove the test container AND its anonymous /data volume (-v), even on Ctrl-C.
# shellcheck disable=SC2329 # invoked by the trap
cleanup() { [ -z "$cid" ] || docker rm -fv "$cid" >/dev/null 2>&1 || true; }
trap cleanup EXIT
trap 'exit 130' INT TERM

ok() { echo "ok   $1"; }
ko() { echo "FAIL $1"; fail=1; }
check() { # check <label> <command...>
  label=$1
  shift
  if "$@" >/dev/null 2>&1; then ok "$label"; else ko "$label"; fi
}
run() { # run <image> <command> [args...]: the command replaces the image entrypoint
  image=$1
  shift
  docker run --rm --entrypoint "$1" "$image" "${@:2}"
}

echo "== $API_IMAGE"
check "api: runs as a non-root user" bash -c "[ \"\$(docker run --rm --entrypoint id '$API_IMAGE' -u)\" != 0 ]"
check "api: image defines a healthcheck" bash -c "docker image inspect '$API_IMAGE' --format '{{json .Config.Healthcheck}}' | grep -q healthz"
check "api: ADMIN_DIST_DIR points to the admin export" bash -c "docker run --rm --entrypoint sh '$API_IMAGE' -c 'test -f \"\$ADMIN_DIST_DIR/index.html\" && test -f \"\$ADMIN_DIST_DIR/admin/index.html\" && test -f \"\$ADMIN_DIST_DIR/join/index.html\"'"
check "api: alembic.ini and alembic/ sit next to src/" run "$API_IMAGE" sh -c 'test -f /app/alembic.ini && test -f /app/alembic/env.py && test -d /app/src/voicelab'
check "api: no environment file anywhere in the image (admin export included)" run "$API_IMAGE" sh -c '! find / -xdev \( -name ".env" -o -name ".env.*" \) -not -path "/proc/*" -print | grep .'
check "api: no .env, .git or tests in the image" run "$API_IMAGE" sh -c '! find / -xdev \( -name ".env" -o -name ".env.*" -o -name ".git" -o -name tests \) -not -path "*/site-packages/*" -not -path "/proc/*" -print | grep .'
echo "-- /app:"
run "$API_IMAGE" ls -la /app || true

# Start the API with a minimal environment on a read-only root filesystem and ask /healthz.
cid=$(docker run -d --name "voicelab-check-$$" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
  -e LIVEKIT_API_KEY=smokekey -e LIVEKIT_API_SECRET=smoke-secret-for-the-image-check-only-0000 \
  "$API_IMAGE") || { ko "api: container did not start"; cid=""; }
if [ -n "$cid" ]; then
  healthy=""
  for _ in $(seq 1 60); do
    status=$(docker inspect --format '{{.State.Health.Status}}' "$cid" 2>/dev/null)
    if [ "$status" = healthy ]; then healthy=1; break; fi
    sleep 2
  done
  if [ -n "$healthy" ]; then ok "api: container becomes healthy (/healthz)"; else ko "api: container not healthy"; docker logs --tail 40 "$cid"; fi
  check "api: serves /admin/ and /scalar" docker exec "$cid" python -c "
import urllib.request as u
for p in ('/admin/', '/join/', '/scalar', '/openapi.json'):
    u.urlopen('http://127.0.0.1:8000' + p, timeout=5)"
  check "api: migrations ran on /data" docker exec "$cid" python -c "
import sqlite3
c = sqlite3.connect('/data/voicelab.db')
assert c.execute('select count(*) from alembic_version').fetchone()[0] == 1"
fi

echo "== $AGENT_IMAGE"
check "agent: runs as a non-root user" bash -c "[ \"\$(docker run --rm --entrypoint id '$AGENT_IMAGE' -u)\" != 0 ]"
check "agent: image defines a healthcheck on the worker port" bash -c "docker image inspect '$AGENT_IMAGE' --format '{{json .Config.Healthcheck}}' | grep -q 8081"
# shellcheck disable=SC2016 # expanded inside the container
check "agent: turn detector weights are in the image" run "$AGENT_IMAGE" sh -c 'test -d "$HF_HOME/hub" && [ "$(du -sm "$HF_HOME" | cut -f1)" -gt 300 ]'
check "agent: IANA time zones available (tzdata)" run "$AGENT_IMAGE" python -c "import zoneinfo; zoneinfo.ZoneInfo('Africa/Porto-Novo')"
check "agent: no proxy variable set" run "$AGENT_IMAGE" sh -c '! env | grep -i -E "^(https?|all)_proxy="'
check "agent: no environment file anywhere in the image" run "$AGENT_IMAGE" sh -c '! find / -xdev \( -name ".env" -o -name ".env.*" \) -not -path "/proc/*" -print | grep .'
# shellcheck disable=SC2016 # expanded inside the container
check "agent: model files are not writable by the runtime user" run "$AGENT_IMAGE" sh -c '! find "$HF_HOME" -writable -print -quit | grep .'
check "agent: no .env, .git or tests in the image" run "$AGENT_IMAGE" sh -c '! find / -xdev \( -name ".env" -o -name ".env.*" -o -name ".git" -o -name tests \) -not -path "*/site-packages/*" -not -path "/proc/*" -print | grep .'
check "agent: the multilingual turn detector is detected as available" run "$AGENT_IMAGE" python -c "
from voicelab.agent import worker  # noqa: I001
assert worker.multilingual_turn_detector_available()"

exit "$fail"
