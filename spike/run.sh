#!/bin/bash
# Spike 1: SSH over WireGuard, CRIU-frozen in netns A, restored in netns B on a different subnet, A destroyed.
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$D/work; PY=$D/.venv/bin/python
U=${SUDO_USER:-bodas}
cleanup() { pkill -f "sshd.*$W/sshd_config" 2>/dev/null; for n in sA sB sS sI; do ip netns del $n 2>/dev/null; done; }
cleanup; rm -rf "$W"; mkdir -p "$W" /run/sshd; chown $U "$W"
eval "$($PY $D/keys.py)"
# topology: router sI, hosts sA 10.0.1.2, sB 10.0.2.2, sS 10.0.3.2
ip netns add sI; ip netns exec sI sysctl -qw net.ipv4.ip_forward=1; ip -n sI link set lo up
i=1; for n in sA sB sS; do
  ip netns add $n; ip -n $n link set lo up
  ip link add v$n type veth peer name r$n
  ip link set v$n netns $n; ip link set r$n netns sI
  ip -n sI addr add 10.0.$i.1/24 dev r$n; ip -n sI link set r$n up
  ip -n $n addr add 10.0.$i.2/24 dev v$n; ip -n $n link set v$n up
  ip -n $n route add default via 10.0.$i.1
  i=$((i+1)); done
mkwg() { # ns addr priv port peerpub allowed endpoint
  ip -n $1 link add wg0 type wireguard; ip -n $1 addr add $2 dev wg0
  ip netns exec $1 $PY $D/wgset.py wg0 $3 $4 $5 $6 $7; ip -n $1 link set wg0 up; }
mkwg sS 10.9.0.1/24 $PRIV_S 51820 $PUB_A 10.9.0.2/32 -
mkwg sA 10.9.0.2/24 $PRIV_A - $PUB_S 10.9.0.1/32 10.0.3.2:51820
# sshd in sS
ssh-keygen -q -t ed25519 -N '' -f $W/hostkey; ssh-keygen -q -t ed25519 -N '' -f $W/userkey; chown $U $W/userkey*
cat > $W/sshd_config <<C
Port 2222
ListenAddress 10.9.0.1
HostKey $W/hostkey
AuthorizedKeysFile $W/userkey.pub
StrictModes no
UsePAM no
PidFile $W/sshd.pid
C
ip netns exec sS /usr/bin/sshd -f $W/sshd_config -E $W/sshd.log
sleep 0.5
# client in sA: remote prints a counter every 100 ms for 30 s
OUT=$W/out.txt; mkdir -p $W/img
nsenter --net=/run/netns/sA setsid sudo -u $U ssh -n -T -i $W/userkey -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
  10.9.0.1 'for i in $(seq 1 300); do echo $i; sleep 0.1; done; echo DONE' >$OUT 2>$W/ssh.err </dev/null &
sleep 4
PID=$(pgrep -n -f "ssh -n -T -i $W/userkey"); echo "ssh client pid $PID, lines so far: $(wc -l <$OUT)"
nsenter --net=/run/netns/sA criu dump -t $PID -D $W/img --tcp-established --shell-job -v4 -o dump.log && echo DUMP-OK || { echo DUMP-FAIL; tail -25 $W/img/dump.log; cleanup; exit 1; }
T0=$(date +%s.%N)
ip netns del sA && echo "device A destroyed (netns gone), lines at freeze: $(wc -l <$OUT)"
mkwg sB 10.9.0.2/24 $PRIV_A - $PUB_S 10.9.0.1/32 10.0.3.2:51820
nsenter --net=/run/netns/sB criu restore -d -D $W/img --tcp-established --shell-job -v4 -o restore.log && echo RESTORE-OK || { echo RESTORE-FAIL; tail -25 $W/img/restore.log; cleanup; exit 1; }
T1=$(date +%s.%N); echo "freeze->resume gap: $($PY -c "print(round($T1-$T0,3))") s"
for k in $(seq 1 60); do grep -q DONE $OUT && break; sleep 1; done
echo "server sees peer endpoint now:"; ip netns exec sS $PY -c "
from pyroute2 import WireGuard
for m in WireGuard().info('wg0'):
  for p in m.get_attr('WGDEVICE_A_PEERS') or []: print(' ', p.get_attr('WGPEER_A_ENDPOINT'))"
$PY - $OUT <<'P'
import sys
lines=open(sys.argv[1]).read().split()
nums=[int(x) for x in lines if x.isdigit()]
print(f"lines={len(nums)} done={'DONE' in lines} contiguous={nums==list(range(1,len(nums)+1))} last={nums[-1] if nums else None}")
P
echo "ssh stderr:"; cat $W/ssh.err
cleanup
