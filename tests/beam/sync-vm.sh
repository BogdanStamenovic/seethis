#!/bin/bash
# Copy this checkout's COMMITTED HEAD (not the working tree: an edit in progress must not leak into a test
# run) into seethis-vm at ~/seethis-dev/beam-core, plus the local .venv. The guest's view of host
# checkouts has served stale files (virtiofs/overlay, 2026-12-21), so B runs from a copy it can trust.
set -e
here=$(cd "$(dirname "$0")/../.." && pwd)
host=${1:-seethis-vm}
tmp=$(mktemp -d /dev/shm/bc-sync-XXXXXX)
trap 'rm -rf "$tmp"' EXIT
git -C "$here" archive HEAD | tar -x -C "$tmp"
rsync -a --delete --filter 'P .venv/' "$tmp/" "$host:seethis-dev/beam-core/"
rsync -a --delete "$here/.venv/" "$host:seethis-dev/beam-core/.venv/"
echo "synced $(git -C "$here" rev-parse --short HEAD) to $host:seethis-dev/beam-core"
