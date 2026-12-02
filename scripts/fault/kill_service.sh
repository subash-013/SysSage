#!/usr/bin/env bash
# Create and crash a throwaway unit. Expected: service_failed event.
set -euo pipefail
NAME="syssage-fault-$$"
systemd-run --user --unit="$NAME" -p Restart=no sh -c 'sleep 2; exit 1' || true
sleep 5
systemctl --user status "$NAME" --no-pager || true
systemctl --user reset-failed "$NAME" 2>/dev/null || true
