#!/bin/bash
# Spike 2: same as spike 1, but device B is a separate QEMU VM (own kernel instance, own RAM).
# The CRIU image goes A -> B in RAM only (tmpfs), ChaCha20-Poly1305 encrypted over TCP.
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$D/work2; PY=$D/.venv/bin/python
U=${SUDO_USER:-bodas}
cleanup() { pkill -f "sshd.*$W/sshd_config" 2>/dev/null; for n in sA sS sI; do ip netns del $n 2>/dev/null; done; ip link del tapB 2>/dev/null; rm -rf /dev/shm/seethis-img; }
cleanup; rm -rf "$W"; mkdir -p "$W" /run/sshd; chown $U "$W"
$PY $D/keys.py > $W/env; source $W/env; head -c32 /dev/urandom > $W/beam.key
ip netns add sI; ip netns exec sI sysctl -qw net.ipv4.ip_forward=1; ip -n sI link set lo up
for spec in sA:1 sS:3; do n=${spec%:*}; i=${spec#*:}
  ip netns add $n; ip -n $n link set lo up
  ip link add v$n type veth peer name r$n; ip link set v$n netns $n; ip link set r$n netns sI
  ip -n sI addr add 10.0.$i.1/24 dev r$n; ip -n sI link set r$n up
  ip -n $n addr add 10.0.$i.2/24 dev v$n; ip -n $n link set v$n up; ip -n $n route add default via 10.0.$i.1; done
mkwg() { ip -n $1 link add wg0 type wireguard; ip -n $1 addr add $2 dev wg0
  ip netns exec $1 $PY $D/wgset.py wg0 $3 $4 $5 $6 $7; ip -n $1 link set wg0 up; }
mkwg sS 10.9.0.1/24 $PRIV_S 51820 $PUB_A 10.9.0.2/32 -
mkwg sA 10.9.0.2/24 $PRIV_A - $PUB_S 10.9.0.1/32 10.0.3.2:51820
ssh-keygen -q -t ed25519 -N '' -f $W/hostkey; ssh-keygen -q -t ed25519 -N '' -f $W/userkey; chown $U $W/userkey*
printf 'Port 2222\nListenAddress 10.9.0.1\nHostKey %s/hostkey\nAuthorizedKeysFile %s/userkey.pub\nStrictModes no\nUsePAM no\nPidFile %s/sshd.pid\n' $W $W $W > $W/sshd_config
ip netns exec sS /usr/bin/sshd -f $W/sshd_config -E $W/sshd.log
# device B: VM on a tap that we then plug into the router netns
ip tuntap add tapB mode tap
PATH=$D/.venv/bin:$PATH $D/.venv/bin/vng --run /boot/vmlinuz-linux --busybox $D/bin/busybox --disable-microvm --memory 1G \
  --rwdir $W --qemu-opts="-netdev tap,id=nb,ifname=tapB,script=no,downscript=no -device virtio-net-pci,netdev=nb" \
  --exec "$D/vm_b.sh $D $W" > $W/vng.log 2>&1 &
VMP=$!
sleep 1; ip link set tapB netns sI; ip -n sI addr add 10.0.2.1/24 dev tapB; ip -n sI link set tapB up
OUT=$W/out.txt
nsenter --net=/run/netns/sA setsid sudo -u $U ssh -n -T -i $W/userkey -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
  10.9.0.1 'for i in $(seq 1 300); do echo $i; sleep 0.1; done; echo DONE' >$OUT 2>$W/ssh.err </dev/null &
for k in $(seq 1 300); do [ -e $W/vm.ready ] && break; sleep 0.1; done
[ -e $W/vm.ready ] || { echo "VM never became ready"; cat $W/vng.log | tail; cleanup; exit 1; }
sleep 1
PID=$(pgrep -n -f "ssh -n -T -i $W/userkey"); echo "A: ssh pid $PID, lines so far: $(wc -l <$OUT)"
mkdir -p /dev/shm/seethis-img
T0=$(date +%s.%N)
nsenter --net=/run/netns/sA criu dump -t $PID -D /dev/shm/seethis-img --tcp-established --shell-job -o dump.log && echo DUMP-OK || { echo DUMP-FAIL; grep Error /dev/shm/seethis-img/dump.log; cleanup; exit 1; }
T1=$(date +%s.%N)
L0=$(wc -l <$OUT); ip netns del sA && echo "A: destroyed, lines at freeze: $L0"
nsenter --net=/run/netns/sI $PY $D/beam.py send $W/beam.key /dev/shm/seethis-img 10.0.2.2 9000
rm -rf /dev/shm/seethis-img
for k in $(seq 1 2000); do [ $(wc -l <$OUT) -gt $L0 ] && break; sleep 0.005; done; T3=$(date +%s.%N)
wait $VMP
cat $W/vm.log
T2=$(cat $W/restored.ts 2>/dev/null || echo 0)
$PY -c "print(f'dump {($T1-$T0):.3f} s, freeze -> first new line on B (host clock) {($T3-$T0):.3f} s')"
echo "server sees peer endpoint:"; ip netns exec sS $PY -c "
from pyroute2 import WireGuard
for m in WireGuard().info('wg0'):
  for p in m.get_attr('WGDEVICE_A_PEERS') or []: print(' ', p.get_attr('WGPEER_A_ENDPOINT'))"
$PY - $OUT <<'P'
import sys
w=open(sys.argv[1]).read().split(); n=[int(x) for x in w if x.isdigit()]
print(f"lines={len(n)} done={'DONE' in w} contiguous={n==list(range(1,len(n)+1))}")
P
echo "host boot id: $(cat /proc/sys/kernel/random/boot_id)"
cleanup
