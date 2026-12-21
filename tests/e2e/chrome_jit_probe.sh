#!/bin/bash
# one fresh session per V8 flag, one send-style cycle, hot-loop canary: which flags keep a restored renderer alive
# usage: chrome_jit_probe.sh "--js-flags=--no-sparkplug" ...   ("" = JIT on, no flag)
D=$(cd "$(dirname "$0")" && pwd); R=$D/../..; cd "$R"
for f in "$@"; do
  for s in $(bin/seethis sessions | awk '/bchrome/{print $1}'); do bin/seethis stop $s >/dev/null 2>&1; done
  for u in $(systemctl list-units --type=scope --no-legend | awk '/seethis-session-bch/{print $1}'); do sudo -n systemctl kill -s KILL $u; done
  python3 tests/e2e/bch_clean_profiles.py >/dev/null
  ID=$(YT= PLAY=5 SEETHIS_CHROME_JIT=1 CHROME_EXTRA="$f" tests/e2e/chrome_session_new.sh 2>/dev/null)
  out=$(CYC_BISECT=loop CYC_IDLE=2 timeout 300 .venv/bin/python tests/e2e/chrome_send_cycle.py $ID 1 2>&1); echo "$out" > /dev/shm/bch-jit-$(echo "$f" | tr -c "a-z0-9" _).txt
  loops=$(echo "$out" | grep "\"step\"" | grep -o "page2:loop[0-9]\", \"[A-Za-z]*" | sed 's/"page2://; s/", "/=/' | tr '\n' ' ')
  dumps=$(ls "$(tail -1 /dev/shm/bch-profiles.list)"/config/google-chrome/Crash\ Reports/completed/ 2>/dev/null | grep -c dmp)
  pass=$(echo "$out" | grep '"i"' | grep -o '"pass": [a-z]*')
  echo "flag=[$f] $loops crash_dumps=$dumps $pass"
done
for s in $(bin/seethis sessions | awk '/bchrome/{print $1}'); do bin/seethis stop $s >/dev/null 2>&1; done
for u in $(systemctl list-units --type=scope --no-legend | awk '/seethis-session-bch/{print $1}'); do sudo -n systemctl kill -s KILL $u; done
