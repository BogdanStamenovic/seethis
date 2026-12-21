#!/bin/bash
# Copy this checkout into seethis-vm at ~/seethis-dev/beam-core: the guest's view of host checkouts has
# served stale files (virtiofs/overlay, 2026-12-21), so B runs from a copy it can trust.
set -e
here=$(cd "$(dirname "$0")/../.." && pwd)
rsync -a --delete --exclude .git --exclude 'spike/work*' --exclude __pycache__ "$here/" "${1:-seethis-vm}:seethis-dev/beam-core/"
