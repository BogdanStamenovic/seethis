#!/bin/bash
# Phase 2, B side (root): receive pre-stage + freeze payload, restore the Chrome tree, verify over DevTools.
# Args: work dir, site IP (reached through nsbridge from netns cB, same as on A).
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$1; S_IP=$2; PY=$D/../.venv/bin/python; U=bodas; P=/dev/shm/seethis-chrome-b; PORT=9124
pkill -f "^$PY $D/beamz.py recv" 2>/dev/null; rm -rf $P; mkdir -p $P
echo "B: $(cat /etc/hostname), kernel $(uname -r)"
$PY $D/beamz.py recv $W/beam.key $P/pre 9100 > $P.log1 2>&1 &
RP=$!; while [ ! -e $P/pre.ready ]; do sleep 0.05; done; echo READY; wait $RP; cat $P.log1; rm -f $P/pre.ready
$PY $D/beamz.py recv $W/beam.key $P/frz 9100 > $P.log2 2>&1 &
RP=$!; while [ ! -e $P/frz.ready ]; do sleep 0.05; done; echo STAGED; wait $RP; cat $P.log2; R0=$(date +%s.%N)
# the user's data (profile, HOME) becomes B's own copy at the same path
rm -rf $W/profile $W/home; cp -a $P/frz/root$W/. $W/
# shipped files and identical-elsewhere files are bound over B's paths in a private mount ns only
cat > $P/binds.sh <<EOS
set -e
awk '\$1=="map"{print \$2, \$3}' $P/pre/match.txt | while read a b; do mkdir -p \$(dirname \$a); [ -e \$a ] || touch \$a; mount --bind \$b \$a; done
for R in $P/pre/root $P/frz/root; do (cd \$R && find . -type f ! -path ".$W/*") | while read f; do t=\${f#.}; mkdir -p \$(dirname \$t); [ -e \$t ] || touch \$t; mount --bind \$R\$t \$t; done; done
nsenter --net=/run/netns/cB criu restore -d -D $P/frz/img --tcp-close --file-locks -o restore.log
EOS
ip netns del cB 2>/dev/null; ip netns add cB; ip -n cB link set lo up; ip -n cB addr add $S_IP/32 dev lo
python3 $D/nsbridge.py cB $S_IP 9101 $S_IP 9101 & BR=$!
unshare -m --propagation private bash $P/binds.sh && echo RESTORE-OK || { echo RESTORE-FAIL; grep -E 'Error' $P/frz/img/restore.log | head; kill $BR; ip netns del cB; exit 1; }
R1=$(date +%s.%N)
N="nsenter --net=/run/netns/cB"; C="$N setpriv --reuid=$U --regid=$(id -g $U) --init-groups python3 $D/cdp.py $PORT"
timeout 60 $C state > $W/stateB.json; R2=$(date +%s.%N)
python3 -c "print(f'B: restore {($R1-$R0):.3f} s, DevTools state read +{($R2-$R1):.3f} s; restored at {$R1:.3f} (B clock)')"
python3 - $W/stateA.json $W/stateB.json <<'P'
import json, sys
a, b = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
for t in b["tabs"]: print("  B tab", t["url"], t.get("who"), t.get("ls"), t.get("draft"))
print("B: same tabs:", [t["url"] for t in a["tabs"]] == [t["url"] for t in b["tabs"]], " cookies same:", a["cookies"] == b["cookies"])
P
T=$($N curl -s localhost:$PORT/json/list | python3 -c "import json,sys;print([t['id'] for t in json.load(sys.stdin) if t['url'].endswith('/app/home')][0])")
echo "B: live JS var + new fetch: $(timeout 30 $C eval $T "fetch('/whoami').then(r=>r.text()).then(t=>[window.__live, t])")"
echo "B: $(timeout 30 $C shot $T $W/shotB.png)"
if [ ${LINGER:-0} -gt 0 ]; then sleep $LINGER; NT=$(timeout 30 $C open http://$S_IP:9101/app/after-linger)
  echo "B: after ${LINGER} s: new tab $(timeout 30 $C eval $NT "document.getElementById('who').innerText")"; fi
[ -S /tmp/.X11-unix/X137 ] && $N setpriv --reuid=$U --regid=$(id -g $U) --init-groups env DISPLAY=:137 timeout 20 import -window root $W/xrootB.png 2>/dev/null \
  && echo "B: X root window grabbed from the restored Xvfb: $(stat -c %s $W/xrootB.png) bytes"
echo "B: processes $(ps -eo args | grep -c "^$D/bin/x159/opt/google/chrome/chrome")"
timeout 20 $C close >/dev/null; sleep 1; kill $BR; ip netns del cB
pkill -9 -f "^$D/bin/"; rm -f /tmp/.X11-unix/X137  # Xvfb outlives Chrome's Browser.close
