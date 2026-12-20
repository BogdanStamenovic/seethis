#!/bin/bash
# Phase 2: restore the dumped Chrome into a fresh netns (same address), then check it over DevTools. Run as root.
# Args: work dir, image dir, netns name, extra criu flags...
D=$(cd "$(dirname "$0")" && pwd); W=$1; P=$2; NS=$3; shift 3
$D/net2.sh dev $NS
T0=$(date +%s.%N)
nsenter --net=/run/netns/$NS criu restore -d -D $P --tcp-established -o restore.log -v4 "$@"; RC=$?
T1=$(date +%s.%N)
echo "restore rc=$RC $(python3 -c "print(f'{$T1-$T0:.3f} s')")"
grep -E 'Error' $P/restore.log | head -8
[ $RC = 0 ] || exit 1
timeout 60 nsenter --net=/run/netns/$NS python3 $D/cdp.py 9124 state > $W/stateR.json; T2=$(date +%s.%N)
echo "devtools state after restore: rc=$? +$(python3 -c "print(f'{$T2-$T1:.3f} s')")"
python3 - $W/stateA.json $W/stateR.json <<'P'
import json, sys
a, b = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
for t in b["tabs"]: print(" ", t["url"], t.get("who"), t.get("ls"), t.get("draft"))
print("same tabs:", [t["url"] for t in a["tabs"]] == [t["url"] for t in b["tabs"]], " cookies same:", a["cookies"] == b["cookies"])
P
# live JS heap state + a fresh authenticated request from the restored browser
HOME_T=$(nsenter --net=/run/netns/$NS curl -s localhost:9124/json/list | python3 -c "import json,sys;print([t['id'] for t in json.load(sys.stdin) if t['url'].endswith('/app/home')][0])")
echo "live JS var + fetch: $(nsenter --net=/run/netns/$NS python3 $D/cdp.py 9124 eval $HOME_T "fetch('/whoami').then(r=>r.text()).then(t=>[window.__live, t])")"
