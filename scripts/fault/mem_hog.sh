#!/usr/bin/env bash
# Allocate memory under a 300M cgroup limit. Expected: oom_kill / memory_low event.
set -euo pipefail
exec systemd-run --user --scope -p MemoryMax=300M --collect \
  python3 -c 'b=[]
while True: b.append(bytearray(10*1024*1024))'
