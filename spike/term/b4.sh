#!/bin/bash
# Spike 4, device B side (root). Args: work dir, S endpoint host:port. Receives the pre-staged files,
# then the image; restores in netns tB with A's files bound over B's, then a fresh client attaches.
set -u
D=$(cd "$(dirname "$0")" && pwd); SP=$(dirname $D); W=$1; SEP=$2; PY=$SP/.venv/bin/python; source $W/env
P=/dev/shm/seethis-termB; SOCK=$W/sock; U=$(stat -c %U $W); BEAMPORT=9200
ip netns del tB 2>/dev/null; ip link del twB 2>/dev/null; rm -rf $P $P.ready
echo "B: $(uname -n), kernel $(uname -r)"
$PY ${BEAM:-$D/beamz.py} recv $W/beam.key $P $BEAMPORT &
RP=$!; while [ ! -e $P.ready ]; do sleep 0.05; done; echo READY
wait $RP; rm -f $P.ready
$PY ${BEAM:-$D/beamz.py} recv $W/beam.key $P $BEAMPORT &
RP=$!; while [ ! -e $P.ready ]; do sleep 0.05; done; echo STAGED
wait $RP; R0=$(date +%s.%N)
ip netns add tB; ip -n tB link set lo up
ip link add twB type wireguard; $PY $SP/wgset.py twB $PRIV_A - $PUB_S 10.9.0.1/32 $SEP
ip link set twB netns tB; ip -n tB addr add 10.9.0.2/24 dev twB; ip -n tB link set twB up
unshare -m --propagation private bash -c "
  cd $P/root && find . -type f | while read f; do t=\${f#.}; mkdir -p \$(dirname \$t); [ -e \$t ] || touch \$t; mount --bind $P/root\$t \$t; done
  # own devpts instance in this private mount ns: CRIU must recreate the pty with A's index (pts/14 on
  # archserver), which fails if that number is taken on B (tested: COLLIDE=1). A fresh instance always has it free.
  if [ \"${PRIVATE_PTS:-1}\" = 1 ]; then mount -t devpts -o newinstance,ptmxmode=0666,mode=620,gid=5 devpts /dev/pts && mount --bind /dev/pts/ptmx /dev/ptmx; fi
  nsenter --net=/run/netns/tB criu restore -d -D $P/img --tcp-established ${CRIU_RESTORE_OPTS:-} -o restore.log" \
  && echo RESTORE-OK || { echo RESTORE-FAIL; grep -i error $P/img/restore.log | head; ip netns del tB; exit 1; }
R1=$(date +%s.%N); echo "MARK restored $R1"
echo "B: restored tree: $(ip netns pids tB | xargs -r ps -o pid=,comm= -p | tr -s ' \n' ' ')"
# a brand-new client, as the user, in B's normal namespaces: like opening a new terminal window
if [ "${HOLDER:-pty}" = tmux ]; then DM=tdrive; SEEN='lastline:R> echo "RV=\$RV PWD=\$PWD HOST=\$\(una@5'; else DM=drive; SEEN='expect:HOST=\$\(una@5'; fi
setpriv --reuid=$U --regid=$(id -g $U) --init-groups $PY $D/term.py $DM $SOCK 'mark:attached' 'expect:seen-54@5' "$SEEN" 'mark:replayed' \
  'send:me -n)"\r' "expect:RV=remote-$TAG PWD=/tmp HOST=$SHOST@20" 'mark:remote-ok' 'send:exit\r' 'expect:L> ' \
  'send:echo "LV=$LV PWD=$PWD HOST=$(uname -n)"\r' "expect:LV=local-$TAG PWD=/usr/lib HOST=$(uname -n)" 'mark:local-ok' screen 'send:exit\r'
sleep 0.5
echo "B: left in tB: $(ip netns pids tB | xargs -r ps -o comm= -p | tr '\n' ' ')"
ip netns pids tB | xargs -r kill -9; ip netns del tB; rm -rf $P $P.ready   # the image holds the session's memory: do not leave it in tmpfs
python3 -c "print(f'B: restore {($R1-$R0):.3f} s')"
