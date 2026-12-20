#!/bin/bash
# Spike 4: an interactive terminal moved mid-typing. Run as root: B_HOST=local (default; B is a fresh
# netns on this box) or B_HOST=arch (the laptop over Tailscale, as spike 3).
# On A, in netns tA: term.py holder owns a pty; on the slave a local bash, from which the user ssh'd
# (over our WireGuard, twA -> twS) into the server and typed half a command. The whole tree
# (holder + bash + ssh) is dumped, A is killed, B restores it and a new client attaches to the
# holder's unix socket, sees the screen, finishes the line, and the command runs on the server.
set -u
D=$(cd "$(dirname "$0")" && pwd); SP=$(dirname $D); W=$D/work; PY=$SP/.venv/bin/python
U=${SUDO_USER:-bodas}; G=$(id -g $U); B=${B_HOST:-local}
if [ $B = local ]; then B_IP=127.0.0.1; S_IP=127.0.0.1; else B_IP=${B_IP:-100.103.46.118}; S_IP=${S_IP:-100.72.2.62}; fi
BEAMPORT=9200
# fresh free port per run: a deleted netns frees its wg socket lazily
while :; do SPORT=$((51950 + RANDOM % 50)); ss -Hlun "sport = :$SPORT" | grep -q . || break; done
P=/dev/shm/seethis-termA; SOCK=$W/sock; TAG=$RANDOM; H=${HOLDER:-pty}
bx() { if [ $B = local ]; then bash -c "$1"; else sudo -u $U ssh $B "$1"; fi; }   # shell on B, as the user
drv() { setpriv --reuid=$U --regid=$G --init-groups $PY $D/term.py $DM $SOCK "$@"; }
treepids() { local q=$1 all=$1; while [ -n "$q" ]; do q=$(ps -o pid= --ppid "$(echo $q | tr ' ' ,)" | tr -d ' ' | tr '\n' ' '); all="$all $q"; done; echo $all; }
cleanup() { [ -n "${BP:-}" ] && kill $BP 2>/dev/null; pkill -f "^/usr/bin/sshd -f $W/sshd_config" 2>/dev/null; for n in tA tS; do ip netns del $n 2>/dev/null; done
  ip link del twS 2>/dev/null; ip link del twA 2>/dev/null; rm -rf $P; }
$D/clean4.sh; rm -rf "$W"; mkdir -p "$W" /run/sshd; chown $U "$W"
$PY $SP/keys.py > $W/env; echo TAG=$TAG SHOST=$(uname -n) >> $W/env; head -c32 /dev/urandom > $W/beam.key; chown $U $W/env $W/beam.key; source $W/env
for n in tA tS; do ip netns add $n; ip -n $n link set lo up; done
ip link add twS type wireguard; $PY $SP/wgset.py twS $PRIV_S $SPORT $PUB_A 10.9.0.2/32 -
ip link set twS netns tS; ip -n tS addr add 10.9.0.1/24 dev twS; ip -n tS link set twS up
ip link add twA type wireguard; $PY $SP/wgset.py twA $PRIV_A - $PUB_S 10.9.0.1/32 127.0.0.1:$SPORT
ip link set twA netns tA; ip -n tA addr add 10.9.0.2/24 dev twA; ip -n tA link set twA up
ssh-keygen -q -t ed25519 -N '' -f $W/hostkey; ssh-keygen -q -t ed25519 -N '' -f $W/userkey; chown $U $W/userkey*
printf 'Port 2222\nListenAddress 10.9.0.1\nHostKey %s/hostkey\nAuthorizedKeysFile %s/userkey.pub\nStrictModes no\nUsePAM no\nPidFile %s/sshd.pid\n' $W $W $W > $W/sshd_config
nsenter --net=/run/netns/tS /usr/bin/sshd -f $W/sshd_config -E $W/sshd.log
if [ $B = local ]; then HOLDER=$H $D/b4.sh $W $S_IP:$SPORT > $W/b.log 2>&1 &
else bx "mkdir -p $W" && sudo -u $U scp -q $W/env $W/beam.key $B:$W/ && sudo -u $U ssh $B "sudo -n env BEAM=${BEAM:-} HOLDER=$H $D/b4.sh $W $S_IP:$SPORT" > $W/b.log 2>&1 & fi
BP=$!
# the user's terminal session: holder -> bash (pty slave as ctty). env -i: no SSH_AUTH_SOCK, no agent
# socket to an outside process, which CRIU could not dump.
# HOLDER=pty: our term.py holder; tmux: a tmux server holds the pty instead
if [ $H = tmux ]; then HCMD=(tmux -S $SOCK -f /dev/null new-session -d -x 200 -y 50 bash --norc --noprofile -i); HPAT="^tmux -S $SOCK"; DM=tdrive
else HCMD=(/usr/bin/python3 -I $D/term.py holder $SOCK -- bash --norc --noprofile -i); HPAT="^/usr/bin/python3 -I $D/term.py holder"; DM=drive; fi
(cd $W && nsenter --net=/run/netns/tA setsid -f setpriv --reuid=$U --regid=$G --init-groups \
  env -i HOME=/home/$U USER=$U PATH=/usr/bin TERM=xterm-256color LANG=C.UTF-8 PS1='L> ' "${HCMD[@]}" </dev/null >/dev/null 2>&1)
for k in $(seq 1 50); do [ -S $SOCK ] && break; sleep 0.1; done
SSHC="ssh -tt -F /dev/null -i $W/userkey -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR 10.9.0.1 \"env PS1='R> ' bash --norc --noprofile -i\""
drv 'expect:L> ' "send:export LV=local-$TAG; cd /usr/lib; echo A-\$((6*7))\r" 'expect:A-42' "send:$SSHC\r" 'expect:\nR> @15' \
  "send:export RV=remote-$TAG; cd /tmp; echo seen-\$((6*9))\r" 'expect:seen-54' 'send:echo "RV=$RV PWD=$PWD HOST=$(una' 'expect:HOST=\$\(una' \
  > $W/driveA.log 2>&1 || { echo "A: session setup failed"; cat $W/driveA.log; cleanup; exit 1; }
echo "A: user typed a partial line on the remote shell (not yet Enter)"
for k in $(seq 1 200); do grep -qs READY $W/b.log && break; sleep 0.1; done
grep -q READY $W/b.log || { echo "B never became ready"; cat $W/b.log; cleanup; exit 1; }
HP=$(pgrep -n -f "$HPAT"); PIDS=$(treepids $HP)
echo "A: tree $(for p in $PIDS; do echo -n "$p:$(cat /proc/$p/comm) "; done)"
{ for p in $PIDS; do readlink /proc/$p/exe; awk '$6 ~ /^\// {print $6}' /proc/$p/maps; done; } | sort -u > $W/mapped.txt
sha256sum $(cat $W/mapped.txt) | sort > $W/hA.txt
bx "sha256sum $(tr '\n' ' ' < $W/mapped.txt) 2>/dev/null" | sort > $W/hB.txt
comm -23 $W/hA.txt $W/hB.txt | awk '{print $2}' > $W/need.txt
echo "A: $(wc -l <$W/mapped.txt) mapped files, $(wc -l <$W/need.txt) differ on B: $(xargs -r -a $W/need.txt -n1 basename | tr '\n' ' ')"
mkdir -p $P/root; while read f; do mkdir -p $P/root$(dirname $f); cp -a $f $P/root$f; done < $W/need.txt
$PY ${BEAM:-$D/beamz.py} send $W/beam.key $P $B_IP $BEAMPORT && echo "A: pre-staged $(du -sh $P/root | cut -f1) on B"
for k in $(seq 1 600); do grep -q STAGED $W/b.log && break; sleep 0.1; done
rm -rf $P; mkdir -p $P/img $P/root
T0=$(date +%s.%N)
nsenter --net=/run/netns/tA criu dump -t $HP -D $P/img --tcp-established ${CRIU_DUMP_OPTS:-} --leave-stopped -o dump.log && echo DUMP-OK \
  || { echo DUMP-FAIL; grep -i error $P/img/dump.log; cleanup; exit 1; }
T1=$(date +%s.%N)
for p in $PIDS; do for f in /proc/$p/fd/*; do t=$(readlink $f); [ -f "$t" ] && echo $t; done; done | sort -u > $W/files.txt
while read f; do mkdir -p $P/root$(dirname $f); cp -a $f $P/root$f; done < $W/files.txt
PTS=$(readlink /proc/$(echo $PIDS | cut -d' ' -f2)/fd/0); echo "A: session pty $PTS"
kill -9 $PIDS; ip netns del tA;
# COLLIDE=1 (local only): something else grabs the same pty number before B restores
if [ "${COLLIDE:-}" ]; then setsid -f python3 -c "
import os,time
fds=[]
while True:
    fd=os.open('/dev/ptmx',os.O_RDWR|os.O_NOCTTY); fds.append(fd)
    if os.ptsname(fd)=='$PTS': break
for f in fds[:-1]: os.close(f)
time.sleep(60)" >/dev/null 2>&1; sleep 0.3; echo "A: $PTS now held by another process"; fi
 [ "${KEEP_SOCK:-}" ] || rm -f $SOCK
echo "A: tree killed, netns + WireGuard gone"
T2=$(date +%s.%N)
$PY ${BEAM:-$D/beamz.py} send $W/beam.key $P $B_IP $BEAMPORT
T3=$(date +%s.%N)
echo "A: in-freeze payload: $(wc -l <$W/files.txt) open files + $(du -sh $P/img | cut -f1) image"
wait $BP
echo "----- B -----"; cat $W/b.log
$PY - $T0 $T1 $T2 $T3 $W/b.log <<'PYEOF'
import sys, re
t0, t1, t2, t3 = map(float, sys.argv[1:5]); log = open(sys.argv[5]).read()
print(f"A: dump {t1-t0:.3f} s, package+kill {t2-t1:.3f} s, transfer {t3-t2:.3f} s")
for name in ("restored", "attached", "replayed", "remote-ok", "local-ok"):
    m = re.search(rf"MARK {name} ([0-9.]+)", log)
    print(f"freeze -> {name:9s}: " + (f"{float(m.group(1)) - t0:.3f} s" if m else "MISSING"))
print("RESULT:", "PASS" if "MARK local-ok" in log else "FAIL")
PYEOF
echo "S sees peer after B:"; nsenter --net=/run/netns/tS $PY $SP/peer.py twS
cleanup
