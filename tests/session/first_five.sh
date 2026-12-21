#!/bin/bash
# The README's "first five minutes", run for real so its output can be pasted, not invented.
# Run on archserver as the user, from this checkout:  tests/session/first_five.sh B_HOST B_DIR
# B_DIR: this same code on B (the VM rig copies it to ~/seethis-dev/beam-session). The lines printed are
# what a person types ("seethis ..."); what runs is this checkout here and B_DIR on B, so both ends run
# the same code. Leaves nothing running.
set -u
B=${1:-seethis-vm}
BDIR=${2:-/home/bodas/seethis-dev/beam-session}
A_DIR=$(cd "$(dirname "$0")/../.." && pwd)
A=$(uname -n)  # not `hostname`: the VM batch environment has none (it sent to host "tk")
export SEETHIS_REMOTE=$BDIR/bin/seethis
cd "$A_DIR"
# whatever breaks, leave nothing running on either machine
cleanup() { "$A_DIR/bin/seethis" stop tk >/dev/null 2>&1; ssh "$B" "$BDIR/bin/seethis stop tk" >/dev/null 2>&1; }
trap cleanup EXIT
show() { echo "\$ $1"; }
here() { show "seethis $*"; "$A_DIR/bin/seethis" "$@" 2>&1; echo; }
there() { show "seethis $*    # on $B"; ssh "$B" "cd ~ && SEETHIS_REMOTE=$A_DIR/bin/seethis $BDIR/bin/seethis $*" 2>&1; echo; }

here doctor "$B"
here run --gui --name tk -- python3 tests/session/tkstate.py
sleep 3
here sessions
here list
# interactively `seethis send HOST` opens a picker (type to search) and asks [Y/n]; --yes answers it here
here send "$B" tk --yes
sleep 2
there sessions
there send "$A" tk --yes
sleep 2
here sessions
here stop tk
here sessions
