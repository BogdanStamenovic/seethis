#!/bin/bash
# The session tests against the laptop (`ssh arch`), both directions. Run on archserver as bodas from this
# checkout once the laptop is back:  tests/session/laptop_round.sh [LAPTOP]
# The laptop has different package builds than archserver, so unlike seethis-vm this exercises the
# pre-staging of differing libraries. It gets this checkout rsynced to ~/seethis-dev/beam-session (the
# same code on both sides: protocol 2 refuses a peer that differs) with its own venv.
# view_follow runs with desktop "none": the viewer opens on the laptop's real login for a few seconds,
# and nothing drives or screenshots that screen. Audio plays into a temporary null sink, never a speaker;
# if loading that sink would take over the laptop's default output, the test stops instead.
set -u
L=${1:-arch}
A_DIR=$(cd "$(dirname "$0")/../.." && pwd)
B_DIR=/home/bodas/seethis-dev/beam-session
LOG=/tmp/claude-1000/bs-laptop-$(date +%m%d-%H%M)
mkdir -p "$LOG"
rc=0
step() { local name=$1; shift; echo "== $name"; "$@" > "$LOG/$name.log" 2>&1; local r=$?
  grep -vE '^  ok' "$LOG/$name.log" | tail -8; echo "   exit $r, log $LOG/$name.log"; [ $r = 0 ] || rc=1; }

ssh -o ConnectTimeout=5 "$L" true || { echo "laptop $L unreachable"; exit 2; }
echo "== sync to $L:$B_DIR"
rsync -a --delete --exclude .venv --exclude bin/pa --exclude __pycache__ --exclude .git "$A_DIR/" "$L:$B_DIR/" || exit 1
ssh "$L" "cd $B_DIR && uv venv -q --allow-existing -p 3.14 .venv && uv pip install -q -p .venv/bin/python -r requirements-beam.txt" || exit 1
ssh "$L" "cd $B_DIR && bin/seethis doctor archserver" | tail -5

step roundtrip-from-archserver python3 "$A_DIR/tests/session/send_roundtrip.py" "$L" "$B_DIR" archserver
step roundtrip-from-laptop ssh "$L" "cd ~ && python3 $B_DIR/tests/session/send_roundtrip.py archserver $A_DIR $L"
step viewer-on-laptop ssh "$L" "cd ~ && A_DIR=$A_DIR python3 $B_DIR/tests/session/view_follow.py archserver $L none"
# silent: the tone plays into a temporary null sink on each machine, unloaded at the end
step audio python3 "$A_DIR/tests/session/audio_move.py" "$L" "$B_DIR" archserver
echo "logs: $LOG"
exit $rc
