#!/bin/bash
# N send-style cycles, a fresh Chrome session each (a restored session cannot be dumped again until core's
# crashpad-session fix), the standard tabs (YT= for none), verdict by chrome_check. One JSON line per cycle.
# usage: chrome_cycles.sh N [YouTube URL]
D=$(cd "$(dirname "$0")" && pwd); R=$D/../..; cd "$R"; N=$1; YTU=${2:-}
clean() {
  for s in $(bin/seethis sessions | awk '/bchrome/{print $1}'); do bin/seethis stop $s >/dev/null 2>&1; done
  for u in $(systemctl list-units --type=scope --no-legend | awk '/seethis-session-bch/{print $1}'); do sudo -n systemctl kill -s KILL $u; done
  python3 tests/e2e/bch_clean_profiles.py >/dev/null
}
for i in $(seq 1 $N); do
  clean
  ID=$(YT="$YTU" PLAY=${PLAY:-12} tests/e2e/chrome_session_new.sh 2>/dev/null)
  out=$(CYC_IDLE=${CYC_IDLE:-5} timeout 400 .venv/bin/python tests/e2e/chrome_send_cycle.py $ID 1 2>/dev/null | grep '"i"')
  dumps=$(ls "$(tail -1 /dev/shm/bch-profiles.list)"/config/google-chrome/Crash\ Reports/completed/ 2>/dev/null | grep -c dmp)
  echo "{\"cycle\": $i, \"crash_dumps\": $dumps, \"r\": ${out:-null}}"
done
clean
