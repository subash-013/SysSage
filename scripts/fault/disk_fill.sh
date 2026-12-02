#!/usr/bin/env bash
# Fill a small tmpfs-less loopback ext4 image past 90 % and clean up afterwards.
# Needs root for mount; expected: disk_space_high event.
set -euo pipefail
IMG="$(mktemp /var/tmp/syssage-fill.XXXXXX)"
MNT="$(mktemp -d /mnt/syssage-fill.XXXXXX)"
cleanup() { umount "$MNT" 2>/dev/null || true; rmdir "$MNT" 2>/dev/null || true; rm -f "$IMG"; }
trap cleanup EXIT
truncate -s 200M "$IMG"
mkfs.ext4 -q "$IMG"
mount -o loop "$IMG" "$MNT"
dd if=/dev/zero of="$MNT/fill" bs=1M count=185 status=none || true
echo "filled; waiting 90 s for the 60 s disk-usage sampler"
sleep 90
