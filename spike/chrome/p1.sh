#!/bin/bash
# Phase 1: carry a logged-in Chrome profile from A (archserver) to B (laptop) and verify over DevTools.
# MODE=graceful (default): Browser.close on A, then ship the profile.
# MODE=hot: copy the profile while Chrome still runs, then SIGKILL it (simulates no clean shutdown).
#   HOT_WAIT=N idles N seconds first (Chrome flushes cookies/session to disk lazily).
# PRUNE=1 (default): leave caches behind (HTTP/code/GPU/shader caches regenerate on B).
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$D/work1; PY=$D/../.venv/bin/python
B=${B_HOST:-arch}; B_IP=${B_IP:-100.103.46.118}; S_IP=${S_IP:-100.72.2.62}; SPORT=9101; PORT=9122
MODE=${MODE:-graceful}; PRUNE=${PRUNE:-1}
S=http://$S_IP:$SPORT; P=/dev/shm/seethis-chrome-a
cleanup() { [ -n "${SITE:-}" ] && kill $SITE 2>/dev/null; pkill -f "^/opt/google/chrome/chrome --headless=new --user-data-dir=$W/profile" 2>/dev/null; rm -rf $P; }
cleanup; rm -rf $W; mkdir -p $W
python3 $D/site.py $S_IP $SPORT $W/site.log & SITE=$!
head -c32 /dev/urandom > $W/beam.key; ssh $B "mkdir -p $W" && scp -q $W/beam.key $B:$W/
ssh $B "$D/b1.sh $W" > $W/b.log 2>&1 & BP=$!
mkdir -p $W/home; HOME=$W/home /opt/google/chrome/google-chrome --headless=new --user-data-dir=$W/profile --password-store=basic --no-first-run --no-default-browser-check \
  --remote-debugging-port=$PORT about:blank > $W/chromeA.log 2>&1 &
python3 $D/cdp.py $PORT wait 30 >/dev/null || { echo "A: chrome did not come up"; cleanup; exit 1; }
TOKEN=$(head -c8 /dev/urandom | xxd -p)
T=$(python3 $D/cdp.py $PORT open $S/login); sleep 1
python3 $D/cdp.py $PORT eval $T "document.querySelector('[name=user]').value='alice'; document.querySelector('[name=pw]').value='hunter2'; document.forms[0].submit(); 1" >/dev/null; sleep 1
python3 $D/cdp.py $PORT eval $T "localStorage.setItem('token','$TOKEN'); sessionStorage.setItem('st','s-$TOKEN'); document.getElementById('draft').value='draft-$TOKEN'; 1" >/dev/null
for p in "app/inbox?x=1" "app/settings%23frag" "app/doc/42"; do python3 $D/cdp.py $PORT open "$S/$p" >/dev/null; done; sleep 1.5
python3 $D/cdp.py $PORT state > $W/stateA.json
echo "A: $(google-chrome-stable --version), logged in, localStorage token=$TOKEN, $(grep -c '"url"' $W/stateA.json) tabs"
for k in $(seq 1 300); do grep -q READY $W/b.log && break; sleep 0.1; done
grep -q READY $W/b.log || { echo "B never became ready"; cat $W/b.log; cleanup; exit 1; }
EXCL=""; [ $PRUNE = 1 ] && EXCL="--exclude=Cache --exclude=Code?Cache --exclude=GPUCache --exclude=DawnGraphiteCache --exclude=DawnWebGPUCache --exclude=GrShaderCache --exclude=GraphiteDawnCache --exclude=ShaderCache --exclude=component_crx_cache --exclude=optimization_guide_model_store --exclude=Safe?Browsing --exclude=SingletonLock --exclude=SingletonSocket --exclude=SingletonCookie"
T0=$(date +%s.%N)
if [ $MODE = graceful ]; then
  python3 $D/cdp.py $PORT close >/dev/null
  for k in $(seq 1 200); do pgrep -f "^/opt/google/chrome/chrome --headless=new --user-data-dir=$W/profile" >/dev/null || break; sleep 0.05; done
  T1=$(date +%s.%N); mkdir -p $P; rsync -a $EXCL $W/profile/ $P/profile/
else
  sleep ${HOT_WAIT:-0}; T0=$(date +%s.%N); T1=$T0; mkdir -p $P; rsync -a $EXCL $W/profile/ $P/profile/
  [ ${FIXEXIT:-1} = 1 ] && python3 $D/fixexit.py $P/profile
  pkill -9 -f "^/opt/google/chrome/chrome --headless=new --user-data-dir=$W/profile"
fi
T2=$(date +%s.%N)
$PY $D/../beam.py send $W/beam.key $P $B_IP 9100 > $W/send.log
T3=$(date +%s.%N)
FULL=$(du -sm $W/profile | cut -f1); SHIP=$(du -sm $P | cut -f1); ENC=$(grep -o '[0-9]* encrypted' $W/send.log)
wait $BP
echo "----- B (laptop) -----"; cat $W/b.log
python3 -c "print(f'A: mode=$MODE prune=$PRUNE; close {($T1-$T0):.3f} s, package {($T2-$T1):.3f} s, transfer {($T3-$T2):.3f} s; profile {$FULL} MB on disk, shipped {$SHIP} MB ($ENC bytes); close started at {$T0:.3f} (A clock)')"
scp -q $B:$W/stateB.json $W/stateB.json
python3 - $W/stateA.json $W/stateB.json $W/site.log $B_IP <<'P'
import json, sys
a, b = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
log = [json.loads(l) for l in open(sys.argv[3])]
def tabs(s): return {t["url"]: t for t in s["tabs"] if t["url"].startswith("http")}
ta, tb = tabs(a), tabs(b)
print(f"tabs A={sorted(ta)}\n     B={sorted(tb)}")
print("same tab URLs:", sorted(ta) == sorted(tb))
for u in sorted(ta):
    x, y = ta[u], tb.get(u, {})
    print(f"  {u.split('9101')[1]:22} who={y.get('who')!r:24} localStorage same={x.get('ls')==y.get('ls')} sessionStorage same={x.get('ss')==y.get('ss')} draft {x.get('draft')!r}->{y.get('draft')!r}")
ca = {c["name"]: c for c in a["cookies"]}; cb = {c["name"]: c for c in b["cookies"]}
for n in ca: print(f"  cookie {n}: session={ca[n]['session']} carried={n in cb and cb[n]['value']==ca[n]['value']}")
bh = [e for e in log if e["ip"] == sys.argv[4]]
print(f"server: {len(bh)} requests from B ({sys.argv[4]}), authenticated as: {sorted(set(str(e.get('user')) for e in bh))}")
P
cleanup
