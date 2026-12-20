#!/bin/bash
# End-to-end check of park / hibernate / resume on a deterministic GPU training
# loop: bare PID (park, then disk) and a systemd --user unit that logs to the
# journal (disk). Each run's (step, loss, checksum) must match an uninterrupted
# reference byte for byte. Needs an NVIDIA GPU, torch, and passwordless sudo.
# Usage: selftest.sh [PYTHON-WITH-TORCH]   Exit 0 = all identical.
set -u
PY=${1:-/mnt/offload/cvoice-venv/bin/python}
H=$(dirname "$(readlink -f "$0")"); S=$H/../../bin/seethis
W=$(mktemp -d /tmp/seethis-selftest.XXXXXX); U=seethis-selftest
fail=0; ok() { echo "PASS $*"; }; bad() { echo "FAIL $*"; fail=1; }
same() { cut -d' ' -f1-3 "$1" | cmp -s - "$W/ref"; }

"$PY" "$H/train.py" 1.0 400 | cut -d' ' -f1-3 > "$W/ref"
[ "$(wc -l < "$W/ref")" = 400 ] || { echo "reference run failed"; exit 1; }

# 1. bare PID: park in RAM, resume, hibernate to disk, resume
setsid "$PY" "$H/train.py" 1.0 400 > "$W/pid.out" 2>&1 < /dev/null & P=$!
sleep 6
$S park $P && sleep 2 && $S resume $P || bad "park/resume pid"
$S hibernate $P && sleep 2 && $S resume $P || bad "hibernate/resume pid"
while kill -0 $P 2>/dev/null; do sleep 1; done
same "$W/pid.out" && ok "bare pid: park + hibernate, output identical" || bad "bare pid output differs"

# 2. systemd --user unit, journal stdout, pipe tree
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/$U.service <<UNIT
[Service]
ExecStart=/bin/sh -c '$PY $H/train.py 1.0 400 | tee $W/unit.out'
Restart=on-failure
UNIT
systemctl --user daemon-reload; systemctl --user start $U; sleep 6
$S hibernate --unit $U || bad "hibernate unit"
sleep 2
[ "$(systemctl --user is-active $U)" != active ] || bad "unit still active after hibernate"
left=$(pgrep -af "train.py 1.0 400" | grep -v "pgrep") && bad "a fresh copy was started while hibernated: $left"
$S resume $U || bad "resume unit"
[ "$(systemctl --user is-active $U)" = active ] || bad "unit not active after resume"
while systemctl --user is-active -q $U; do sleep 1; done
[ "$(systemctl --user show -p Result --value $U)" = success ] || bad "unit did not end with success"
same "$W/unit.out" && ok "systemd unit: hibernate, output identical" || bad "unit output differs"

rm -f ~/.config/systemd/user/$U.service; systemctl --user daemon-reload
[ $fail = 0 ] && rm -rf -- "$W"
exit $fail
