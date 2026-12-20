#!/bin/bash
# Phase 1, device B side (runs as the user on the laptop): receive the profile, start Chrome on it, dump state.
# Args: work dir. Profile lands in tmpfs; Chrome runs headless so the laptop's real session is untouched.
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$1; PY=$D/../.venv/bin/python; P=/dev/shm/seethis-chrome-b; PORT=9123
pkill -f '^/opt/google/chrome/chrome --headless=new --user-data-dir=/dev/shm/seethis-chrome-b' 2>/dev/null; sleep 0.3
rm -rf $P $P.ready; mkdir -p $W
echo "B: $(cat /etc/hostname), $(google-chrome-stable --version)"
$PY $D/../beam.py recv $W/beam.key $P 9100 &
RP=$!; while [ ! -e $P.ready ]; do sleep 0.05; done; echo READY
wait $RP; R0=$(date +%s.%N); rm -f $P.ready
mkdir -p $P/home; HOME=$P/home /opt/google/chrome/google-chrome --headless=new --user-data-dir=$P/profile --password-store=basic --no-first-run --no-default-browser-check \
  --remote-debugging-port=$PORT --restore-last-session > $W/chromeB.log 2>&1 &
python3 $D/cdp.py $PORT wait 30 >/dev/null; R1=$(date +%s.%N)
python3 $D/cdp.py $PORT state > $W/stateB.json; R2=$(date +%s.%N)
python3 -c "print(f'B: received at {$R0:.3f}, devtools up +{($R1-$R0):.3f} s, all tabs loaded+verified +{($R2-$R0):.3f} s (B clock)')"
python3 $D/cdp.py $PORT close >/dev/null; sleep 1
