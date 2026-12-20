#!/bin/bash
# Spike 3, device B side (runs as root on the laptop). Args: work dir, S endpoint host:port.
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$1; SEP=$2; PY=$D/.venv/bin/python; source $W/env
P=/dev/shm/seethis-pkg
ip netns del sB 2>/dev/null; ip link del wgB 2>/dev/null; rm -rf $P $P.ready
echo "B: $(cat /etc/hostname), kernel $(uname -r), $(ip -br addr show wlp0s20f3 2>/dev/null | awk '{print $3}')"
pkill -f '[b]eam.py recv' 2>/dev/null
$PY $D/beam.py recv $W/beam.key $P 9000 &
RP=$!; while [ ! -e $P.ready ]; do sleep 0.05; done; echo READY
wait $RP; rm -f $P.ready
# phase 2 listener up before A freezes; extraction merges the image + open files into the same tree
$PY $D/beam.py recv $W/beam.key $P 9000 &
RP=$!; while [ ! -e $P.ready ]; do sleep 0.05; done; echo STAGED
wait $RP; R0=$(date +%s.%N)
ip netns add sB; ip -n sB link set lo up
ip link add wgB type wireguard; $PY $D/wgset.py wgB $PRIV_A - $PUB_S 10.9.0.1/32 $SEP
ip link set wgB netns sB; ip -n sB addr add 10.9.0.2/24 dev wgB; ip -n sB link set wgB up
# private mount ns: A's exact files bound over B's paths; the restored process lives in this ns
unshare -m --propagation private bash -c "
  cd $P/root && find . -type f | while read f; do t=\${f#.}; mkdir -p \$(dirname \$t); [ -e \$t ] || touch \$t; mount --bind $P/root\$t \$t; done
  nsenter --net=/run/netns/sB criu restore -d -D $P/img --tcp-established --shell-job -o restore.log" \
  && echo RESTORE-OK || { echo RESTORE-FAIL; grep -i error $P/img/restore.log | head; exit 1; }
R1=$(date +%s.%N)
OUT=$P/root$W/out.txt; L0=$(wc -l <$OUT)
for k in $(seq 1 2000); do [ $(wc -l <$OUT) -gt $L0 ] && break; sleep 0.005; done; R2=$(date +%s.%N)
for k in $(seq 1 60); do grep -q DONE $OUT && break; sleep 1; done
echo "B: ssh alive in sB? $(ip netns pids sB | xargs -r ps -o comm= -p | tr '\n' ' ')"
$PY -c "print(f'B: restore {($R1-$R0):.3f} s, restore -> first new line {($R2-$R1):.3f} s; first new line at {$R2:.3f} (B clock)')"
$PY - $OUT <<'P'
import sys
w=open(sys.argv[1]).read().split(); n=[int(x) for x in w if x.isdigit()]
print(f"B: lines={len(n)} done={'DONE' in w} contiguous={n==list(range(1,len(n)+1))}")
P
ip netns del sB
