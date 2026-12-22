#!/usr/bin/env bash
# macOS/Linux port of scripts/deploy.ps1 -- same steps, same order. deploy.ps1 is
# the commented original; read it for the WHY of each step. Added 2026-12-19
# after the move to a Mac: with no PowerShell nothing re-declared the gateway's
# cron jobs, so Gmail ingest and the claims tick silently stopped for ~16 weeks.
#
# Usage: ./scripts/deploy.sh [--skip-preflight] [--skip-turn-check]
set -euo pipefail
cd "$(dirname "$0")/.."

SKIP_PREFLIGHT=0 SKIP_TURN=0
for arg in "$@"; do
  case "$arg" in
    --skip-preflight) SKIP_PREFLIGHT=1 ;;
    --skip-turn-check) SKIP_TURN=1 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

[ -f .env ] || { echo "No root .env. Copy .env.example to .env and fill in the gateway's values." >&2; exit 1; }

dirty=""; [ -n "$(git status --porcelain)" ] && dirty="-dirty"
export APP_VERSION="$(git rev-parse --short HEAD)+$(git rev-parse --abbrev-ref HEAD)$dirty"

docker compose stop gateway >/dev/null 2>&1 || true
[ -n "${SKIP_PULL:-}" ] || docker compose pull gateway >/dev/null  # SKIP_PULL=1 when the registry stalls (2026-12-21: hung 15 min with the gateway stopped)
GATEWAY_VERSION="$(docker compose run --rm --no-deps --entrypoint sh gateway -lc 'node openclaw.mjs --version' | grep -v '^\s*$' | tail -1 || true)"
export GATEWAY_VERSION="${GATEWAY_VERSION:-unknown}"

echo "Deploying"
echo "  APP_VERSION     = $APP_VERSION"
echo "  GATEWAY_VERSION = $GATEWAY_VERSION"

echo "  seeding pre-boot config and the plugin"
docker compose run --rm --no-deps \
  -v "$PWD/app/gateway-plugin:/src:ro" -v "$PWD/scripts:/seed:ro" -v "$PWD/app/gateway-workspace:/workspace:ro" \
  --entrypoint sh gateway /seed/gateway_seed.sh

docker compose up -d --build
docker compose exec -T -u root gateway chown node:node /home/node/.openclaw/media /home/node/.openclaw/media/outbound >/dev/null 2>&1 || true

# Poll to a deadline, never sleep-once-probe-once (see deploy.ps1).
wait_for() {
  local deadline=$((SECONDS + 90))
  until "$@"; do
    [ $SECONDS -ge $deadline ] && return 1
    sleep 5
  done
}
app_ok() { curl -sf --max-time 20 http://127.0.0.1:8000/health >/tmp/openclaw_app_health.json; }
gw_ok() {
  docker compose exec -T gateway node openclaw.mjs health --json 2>/dev/null >/tmp/openclaw_gw_health.json &&
    python3 -c 'import json,sys; sys.exit(0 if json.load(open("/tmp/openclaw_gw_health.json")).get("ok") else 1)'
}

failures=()
echo; echo "--- app /health ---"
if wait_for app_ok; then python3 -m json.tool /tmp/openclaw_app_health.json | head -40; else failures+=("app: /health unreachable after 90s"); fi

echo; echo "--- gateway health ---"
if wait_for gw_ok; then
  python3 - <<'EOF' || failures+=("gateway: plugin errors or telegram error (see above)")
import json, sys
h = json.load(open("/tmp/openclaw_gw_health.json"))
tg = (h.get("channels") or {}).get("telegram") or {}
plugins = h.get("plugins") or {}
print(f"  ok={h.get('ok')}  plugins={','.join(plugins.get('loaded') or [])}")
print(f"  telegram: running={tg.get('running')} connected={tg.get('connected')} lastError={tg.get('lastError')}")
bad = bool(plugins.get("errors")) or (tg.get("lastError") not in (None, "", "not configured"))
sys.exit(1 if bad else 0)
EOF
else
  failures+=("gateway: health unreachable or not ok after 90s")
fi

if [ ${#failures[@]} -gt 0 ]; then
  echo; echo "DEPLOY FAILED -- one runtime is down while the other is up:"
  printf '  - %s\n' "${failures[@]}"
  exit 1
fi

echo; echo "--- cron declarations ---"
docker compose exec -T gateway sh /seed/gateway_cron.sh

if [ $SKIP_PREFLIGHT -eq 1 ]; then
  echo; echo "PREFLIGHT SKIPPED -- the config assertions did not run. This is a gap, not a pass."
else
  echo; echo "--- gateway preflight ---"
  args=(scripts/gateway_preflight.py --session-key "preflight-$(date +%s)")
  [ $SKIP_TURN -eq 1 ] && args+=(--skip-turn)
  # Stdlib-only, but uses 3.10+ syntax; macOS ships 3.9. uv fetches one if needed.
  if python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    python3 "${args[@]}"
  else
    uv run --no-project --python 3.12 python "${args[@]}"
  fi
fi

echo; echo "Deployed. app=$APP_VERSION gateway=$GATEWAY_VERSION"
