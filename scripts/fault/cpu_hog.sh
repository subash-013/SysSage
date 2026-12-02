#!/usr/bin/env bash
# Saturate all CPUs for 120 s. Expected: cpu_high event, top_cpu = the hog.
set -euo pipefail
DURATION="${1:-120}"
if command -v stress-ng >/dev/null; then
  exec stress-ng --cpu "$(nproc)" --timeout "${DURATION}s"
fi
echo "stress-ng not found; using a python busy loop" >&2
pids=()
for _ in $(seq "$(nproc)"); do
  timeout "$DURATION" python3 -c 'while True: pass' &
  pids+=($!)
done
wait "${pids[@]}" 2>/dev/null || true
