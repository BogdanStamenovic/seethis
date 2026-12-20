#!/bin/bash
# Phase 2, cross-device: CRIU-freeze a whole headless Chrome (all ~13 processes) on A and restore it on B.
# Run as root on A. B_HOST=local restores on this same box (the rehearsal before any laptop run).
# Chrome is the 159 .deb extracted under bin/x159; the laptop has the identical build in /opt/google/chrome,
# so those files are bind-mapped on B instead of shipped (bmatch.py checks every hash).
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$D/work3; PY=$D/../.venv/bin/python; U=bodas
B=${B_HOST:-arch}; S_IP=10.77.0.1
if [ $B = local ]; then B_IP=127.0.0.1; RB() { bash -c "$1"; }; else B_IP=${B_IP:-10.77.0.2}; RB() { sudo -u $U ssh $B "$1"; }; fi
CH=$D/bin/x159/opt/google/chrome/chrome; MAP="$D/bin/x159/opt/google/chrome=/opt/google/chrome"
P=/dev/shm/seethis-chrome-a; PORT=9124
FLAGS=${FLAGS:---no-sandbox}
# XMODE=1: headed Chrome on an Xvfb that is part of the dumped tree (xchrome.sh), in its own IPC ns
# (MIT-SHM segments); Chrome maps an unlinked 4 MB metrics file, above CRIU's default 1 MB ghost limit.
LCH=$CH; CRX=""; LENV=""
if [ ${XMODE:-0} = 1 ]; then LCH=$D/xchrome.sh; CRX="--ghost-limit 64M"; LENV="IPCNS=1"; fi
$D/kill2.sh $W; rm -rf $W $P; mkdir -p $W $P/pre/root $P/frz/root $P/frz/img; chown $U $W
head -c32 /dev/urandom > $W/beam.key; chown $U $W/beam.key
RB "mkdir -p $W" && { [ $B = local ] || sudo -u $U scp -q $W/beam.key $B:$W/; }
RB "sudo -n LINGER=${LINGER:-0} $D/b2.sh $W $S_IP" > $D/b2.log 2>&1 & BP=$!
# Chrome's netns cA holds only lo with the site's address; nsbridge carries that one port to the real site.
# So every socket Chrome has is bound to 10.77.0.1 or 127.0.0.1, which B can recreate in its own cB.
ip netns del cA 2>/dev/null; ip netns add cA; ip -n cA link set lo up; ip -n cA addr add $S_IP/32 dev lo
python3 $D/nsbridge.py cA $S_IP 9101 $S_IP 9101 & BR=$!
env $LENV NS=cA SITE_NS=root SITE_IP=$S_IP $D/launch2.sh $W $LCH $FLAGS || { $D/kill2.sh $W; kill $BR; exit 1; }
PID=$(pgrep -f "^[^ ]*/chrome (--headless=new )?--user-data-dir=$W/profile" | head -1)
tree() { python3 - $1 <<'P'
import os, sys
kids = {}
for p in os.listdir("/proc"):
    if p.isdigit():
        try: ppid = int(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[1]); kids.setdefault(ppid, []).append(int(p))
        except OSError: pass
out, todo = [], [int(sys.argv[1])]
while todo: x = todo.pop(); out.append(x); todo += kids.get(x, [])
print(" ".join(map(str, out)))
P
}
TREE=$(tree $PID)
echo "A: chrome tree $(echo $TREE | wc -w) processes, root $PID"
# phase 1 (before the freeze): every mapped file + exe; B reports what it already has
for p in $TREE; do readlink /proc/$p/exe; awk '$6 ~ /^\// && $0 !~ /\(deleted\)$/ {print $6}' /proc/$p/maps; done \
  | grep -v -e "^$W/" -e '^/dev/' | sort -u | while read f; do [ -f "$f" ] && echo "$f"; done > $W/mapped.txt
xargs -a $W/mapped.txt sha256sum > $W/hA.txt
RB "python3 $D/bmatch.py $MAP" < $W/hA.txt > $W/match.txt
echo "A: $(wc -l <$W/mapped.txt) mapped files: $(grep -c ^ok $W/match.txt) identical on B, $(grep -c ^map $W/match.txt) identical under another path, $(grep -c ^need $W/match.txt) to ship"
awk '$1=="need"{print $2}' $W/match.txt | while read f; do mkdir -p $P/pre/root$(dirname $f); cp -a $f $P/pre/root$f; done
cp $W/match.txt $P/pre/
for k in $(seq 1 300); do grep -q READY $D/b2.log && break; sleep 0.1; done
$PY $D/beamz.py send $W/beam.key $P/pre $B_IP 9100 | sed 's/^/A pre-stage: /'
for k in $(seq 1 600); do grep -q STAGED $D/b2.log && break; sleep 0.1; done
# phase 2: the freeze. --network-lock skip: nothing will touch these sockets again on A (tree is killed),
# and the default iptables lock would leave rules in this box's root netns.
T0=$(date +%s.%N)
nsenter --net=/run/netns/cA criu dump -t $PID -D $P/frz/img --tcp-established --network-lock skip --file-locks --leave-stopped $CRX -o dump.log \
  || { echo DUMP-FAIL; grep Error $P/frz/img/dump.log; $D/kill2.sh $W; kill $BR; exit 1; }
T1=$(date +%s.%N)
TREE=$(tree $PID)  # again: renderers started after the first listing are frozen too and must die with the rest
for p in $TREE; do for f in /proc/$p/fd/*; do t=$(readlink $f); [ -f "$t" ] && echo $t; done; done | sort -u > $W/open.txt
grep -v -e "^$W/" -e "^/proc/" -e "^/sys/" $W/open.txt | grep -vxF -f <(awk '$1!="need"{print $2}' $W/match.txt) > $W/open-extra.txt
mkdir -p $P/frz/root$W; rsync -a --exclude=beam.key $W/ $P/frz/root$W/
while read f; do mkdir -p $P/frz/root$(dirname $f); cp -a $f $P/frz/root$f; done < $W/open-extra.txt
kill -9 $TREE; T2=$(date +%s.%N)
echo "A: frozen tree killed; open regular files $(wc -l <$W/open.txt) ($(wc -l <$W/open-extra.txt) outside the work dir); image $(du -sm $P/frz/img | cut -f1) MB raw, work dir $(du -sm $P/frz/root | cut -f1) MB"
$PY $D/beamz.py send $W/beam.key $P/frz $B_IP 9100 | sed 's/^/A freeze payload: /'
T3=$(date +%s.%N)
wait $BP; echo "----- B -----"; cat $D/b2.log
python3 -c "print(f'A: dump {($T1-$T0):.3f} s, package+kill {($T2-$T1):.3f} s, ship {($T3-$T2):.3f} s; freeze at {$T0:.3f} (A clock)')"
echo "site log, requests from B ($B_IP):"; grep "\"$B_IP\"\|\"10.77.0.2\"" $W/site.log | tail -3
pkill -f "^python3 $D/site.py "; kill $BR; ip netns del cA; rm -rf $P
