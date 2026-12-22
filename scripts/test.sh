#!/usr/bin/env bash
# Run both test suites in parallel, in throwaway containers of the built app
# image. No network and no env file, so nothing can reach Gmail, Telegram or an
# LLM, and the live /data is never mounted. Extra packages need a rebuild first.
set -u
cd "$(dirname "$0")/.."
logs=$(mktemp -d)
pids=()
for suite in test_core test_telegram; do
  # The label keeps `docker compose exec app` from picking a test container.
  docker run --rm --network none --label com.docker.compose.project=none -v "$PWD":/repo:ro -w /repo/app \
    --entrypoint python meopenclaw-app "tests/$suite.py" >"$logs/$suite" 2>&1 &
  pids+=($!)
done
failed=0
for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
# Tracebacks inside a log are often a test's deliberate failure; the last line decides.
tail -n 3 "$logs"/*
echo "logs: $logs"
exit $failed
