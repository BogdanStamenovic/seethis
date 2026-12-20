#!/bin/bash
# Runs inside the QEMU VM (device B). Args: spike dir, work dir.
D=$1; W=$2; PY=$D/.venv/bin/python; source $W/env
exec > $W/vm.log 2>&1
modprobe wireguard; mount -t tmpfs tmpfs /dev/shm 2>/dev/null
IF=$(ls /sys/class/net | grep -vE '^(lo)$' | head -1)
ip addr add 10.0.2.2/24 dev $IF; ip link set $IF up; ip route add default via 10.0.2.1
echo "B: up on $IF, kernel $(uname -r), boot id $(cat /proc/sys/kernel/random/boot_id)"
$PY $D/beam.py recv $W/beam.key /dev/shm/img 9000 &
RP=$!
while [ ! -e /dev/shm/img.ready ]; do sleep 0.1; done; touch $W/vm.ready
wait $RP
ip link add wg0 type wireguard; ip addr add 10.9.0.2/24 dev wg0
$PY $D/wgset.py wg0 $PRIV_A - $PUB_S 10.9.0.1/32 10.0.3.2:51820; ip link set wg0 up
criu restore -d -D /dev/shm/img --tcp-established --shell-job -v4 -o restore.log && echo RESTORE-OK || { echo RESTORE-FAIL; grep Error /dev/shm/img/restore.log | head; }
date +%s.%N > $W/restored.ts
for k in $(seq 1 60); do grep -q DONE $W/out.txt && break; sleep 1; done
echo "B: finished, ssh pid alive? $(pgrep -x ssh || echo no)"
