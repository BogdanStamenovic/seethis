#!/bin/bash
# Spike 3: device B is the real laptop `arch` on another network (phone hotspot), reached over Tailscale.
# A = ssh client in netns sA on archserver, talking to sshd (netns sS) over our own WireGuard.
# Beamed to B: the CRIU image plus the exact files A had mapped/open, so B needs no package parity.
# WireGuard sockets are created in the root netns and the interfaces then moved into sS/sA: a wg
# interface keeps its UDP socket in the netns it was created in, so S is reachable on the host IPs.
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$D/work3; PY=$D/.venv/bin/python
U=${SUDO_USER:-bodas}; B=${B_HOST:-arch}; B_IP=${B_IP:-100.103.46.118}; S_IP=${S_IP:-100.72.2.62}; SPORT=$((51821 + RANDOM % 70))  # fresh port per run: a deleted netns frees its wg socket lazily
P=/dev/shm/seethis-pkg
asu() { sudo -u $U "$@"; }
cleanup() { pkill -f "sshd.*$W/sshd_config" 2>/dev/null; for n in sA sS; do ip netns del $n 2>/dev/null; done
  ip link del wgS 2>/dev/null; ip link del wgA 2>/dev/null; rm -rf $P; }
cleanup; rm -rf "$W"; mkdir -p "$W" /run/sshd; chown $U "$W"
$PY $D/keys.py > $W/env; source $W/env; head -c32 /dev/urandom > $W/beam.key; chown $U $W/env $W/beam.key
for n in sA sS; do ip netns add $n; ip -n $n link set lo up; done
ip link add wgS type wireguard; $PY $D/wgset.py wgS $PRIV_S $SPORT $PUB_A 10.9.0.2/32 -
ip link set wgS netns sS; ip -n sS addr add 10.9.0.1/24 dev wgS; ip -n sS link set wgS up
ip link add wgA type wireguard; $PY $D/wgset.py wgA $PRIV_A - $PUB_S 10.9.0.1/32 127.0.0.1:$SPORT
ip link set wgA netns sA; ip -n sA addr add 10.9.0.2/24 dev wgA; ip -n sA link set wgA up
ssh-keygen -q -t ed25519 -N '' -f $W/hostkey; ssh-keygen -q -t ed25519 -N '' -f $W/userkey; chown $U $W/userkey*
printf 'Port 2222\nListenAddress 10.9.0.1\nHostKey %s/hostkey\nAuthorizedKeysFile %s/userkey.pub\nStrictModes no\nUsePAM no\nPidFile %s/sshd.pid\n' $W $W $W > $W/sshd_config
ip netns exec sS /usr/bin/sshd -f $W/sshd_config -E $W/sshd.log
# pairing stand-in: B gets the WG identity and the beam key out of band
asu ssh $B "mkdir -p $W" && asu scp -q $W/env $W/beam.key $B:$W/
asu ssh $B "sudo -n $D/b3.sh $W $S_IP:$SPORT" > $W/b.log 2>&1 &
BP=$!
OUT=$W/out.txt
# setpriv execs straight into ssh: a sudo wrapper here outlives the CRIU kill and holds our stdout open
(cd $W && HOME=/home/$U nsenter --net=/run/netns/sA setsid -f setpriv --reuid=$U --regid=$(id -g $U) --init-groups \
  ssh -n -T -i $W/userkey -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
  10.9.0.1 'for i in $(seq 1 300); do echo $i; sleep 0.1; done; echo DONE' >$OUT 2>$W/ssh.err </dev/null)
for k in $(seq 1 200); do grep -q READY $W/b.log && break; sleep 0.1; done
grep -q READY $W/b.log || { echo "B never became ready"; cat $W/b.log; cleanup; exit 1; }
sleep 1
PID=$(pgrep -n -f "ssh -n -T -i $W/userkey"); echo "A: ssh pid $PID on $(cat /etc/hostname), lines so far: $(wc -l <$OUT)"
# before the freeze: hash the exe + mapped files on both ends, ship only what differs on B
{ readlink /proc/$PID/exe; awk '$6 ~ /^\// {print $6}' /proc/$PID/maps; } | sort -u > $W/mapped.txt
sha256sum $(cat $W/mapped.txt) | sort > $W/hA.txt
asu ssh $B "sha256sum $(tr '\n' ' ' < $W/mapped.txt) 2>/dev/null" | sort > $W/hB.txt
comm -23 $W/hA.txt $W/hB.txt | awk '{print $2}' > $W/need.txt
echo "A: $(wc -l <$W/mapped.txt) mapped files, $(wc -l <$W/need.txt) differ on B: $(xargs -a $W/need.txt -n1 basename | tr '\n' ' ')"
echo "S sees peer before freeze:"; ip netns exec sS $PY $D/peer.py wgS
# phase 1, before the freeze: the differing static files (libraries) go now, not inside the freeze window
while read f; do mkdir -p $P/root$(dirname $f); cp -a $f $P/root$f; done < $W/need.txt
$PY $D/beam.py send $W/beam.key $P $B_IP 9000 && echo "A: pre-staged $(du -sh $P/root | cut -f1) of libraries on B"
for k in $(seq 1 600); do grep -q STAGED $W/b.log && break; sleep 0.1; done
rm -rf $P; mkdir -p $P/img
T0=$(date +%s.%N)
nsenter --net=/run/netns/sA criu dump -t $PID -D $P/img --tcp-established --shell-job --leave-stopped -o dump.log && echo DUMP-OK \
  || { echo DUMP-FAIL; grep Error $P/img/dump.log; cleanup; exit 1; }
T1=$(date +%s.%N)
# the files B must see exactly as A had them: executable, mapped libraries, open regular files
for f in /proc/$PID/fd/*; do t=$(readlink $f); [ -f "$t" ] && echo $t; done | sort -u > $W/files.txt
while read f; do mkdir -p $P/root$(dirname $f); cp -a $f $P/root$f; done < $W/files.txt
kill -9 $PID; L0=$(wc -l <$OUT); ip netns del sA && echo "A: ssh killed, netns + WireGuard gone; lines at freeze: $L0"
T2=$(date +%s.%N)
$PY $D/beam.py send $W/beam.key $P $B_IP 9000
T3=$(date +%s.%N)
echo "A: in-freeze payload: $(wc -l <$W/files.txt) open files ($(du -sh $P/root | cut -f1)) + $(du -sh $P/img | cut -f1) image"
wait $BP
echo "----- B (laptop) -----"; cat $W/b.log
$PY -c "print(f'A: dump {($T1-$T0):.3f} s, package {($T2-$T1):.3f} s, transfer {($T3-$T2):.3f} s; A freeze at {$T0:.3f} (A clock)')"
echo "S sees peer after B:"; ip netns exec sS $PY $D/peer.py wgS
cleanup
