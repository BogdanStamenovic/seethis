#!/bin/bash
# Reset both ends after a failed spike-4 run (root): `clean4.sh all`. run4.sh calls it without `all` at start. Patterns are anchored at argv[0] so they never match the shell running this.
T=/home/bodas/data/seethis/spike/term
kill_local() {
  pkill -9 -f "^/bin/bash $T/b4.sh"; pkill -9 -f "^tmux -S $T/work"; pkill -9 -f "^/home/bodas/data/seethis/spike/.venv/bin/python $T/beamz.py"
  for h in $(pgrep -f "^/usr/bin/python3 -I $T/term.py holder"); do pkill -9 -P $(ps -o pid= --ppid $h | tr -d ' ' | paste -sd,) 2>/dev/null; pkill -9 -P $h; kill -9 $h; done
  ip netns del tB 2>/dev/null; ip link del twB 2>/dev/null; rm -rf /dev/shm/seethis-termB /dev/shm/seethis-termB.ready; }
if [ "${1:-}" = b ]; then kill_local; exit 0; fi
[ "${1:-}" = all ] && { pkill -9 -f "^/bin/bash \./run4\.sh"; pkill -9 -f "^/bin/bash $T/run4\.sh"; }  # not from run4 itself
pkill -9 -f "^/usr/bin/sshd -f $T/work"
kill_local
for n in tA tS; do ip netns del $n 2>/dev/null; done; ip link del twS 2>/dev/null; ip link del twA 2>/dev/null; rm -rf /dev/shm/seethis-termA
[ "${B_HOST:-local}" = local ] || sudo -u ${SUDO_USER:-bodas} ssh ${B_HOST} "sudo -n $T/clean4.sh b"
