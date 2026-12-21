#!/bin/bash
# Prototype mover for the games, used until `seethis send` exists, and to find each game's CRIU blockers.
# Run as root.  lmove.sh start GAME NAME | dump NAME | restore NAME | kill NAME | pids NAME
# NAME selects netns bg-NAME, work dir /dev/shm/bg-games/NAME, image dir /dev/shm/bg-games/NAME.img.
set -u
D=$(cd "$(dirname "$0")" && pwd); U=${SUDO_USER:-bodas}; G0=$(id -g $U)
cmd=$1; shift
rootpid() { local ns=$1 p pp; for p in $(ip netns pids $ns); do pp=$(awk '{print $4}' /proc/$p/stat); ip netns pids $ns | grep -qx $pp || { echo $p; return; }; done; }
case $cmd in
start)
  GAME=$1; N=$2; W=/dev/shm/bg-games/$N; NS=bg-$N; DN=${DN:-$((470 + RANDOM % 30))}
  ip netns del $NS 2>/dev/null; ip netns add $NS; ip -n $NS link set lo up
  rm -rf $W; mkdir -p $W; chown $U $W
  nsenter --net=/run/netns/$NS unshare --ipc setsid -f setpriv --reuid=$U --regid=$G0 --init-groups \
    env -i PATH=/usr/bin:/bin USER=$U SEETHIS_GAMES=/home/$U/.cache/seethis-games RFBPORT=${RFBPORT:-0} \
    /usr/bin/python3 -I $D/reaper.py /bin/bash $D/launch.sh $GAME $W $DN </dev/null >$W/launch.log 2>&1
  for i in $(seq 100); do [ -s $W/env ] && break; sleep 0.05; done; sleep ${SETTLE:-2}
  echo "started $GAME in $NS, root $(rootpid $NS), $(cat $W/env)" ;;
pids) ip netns pids bg-$1 | xargs -r ps -o pid=,ppid=,comm= -p ;;
dump)
  N=$1; NS=bg-$N; I=/dev/shm/bg-games/$N.img; R=$(rootpid $NS); rm -rf $I; mkdir -p $I
  T0=$(date +%s.%N)
  # criu runs in the root's mount ns: a tree restored earlier lives in a private restore mount ns, and
  # dumping it from outside makes CRIU try to dump that mount ns (fails: "FS mnt ... unsupported")
  nsenter --mount=/proc/$R/ns/mnt --net=/run/netns/$NS criu dump -t $R -D $I --tcp-established --network-lock skip --file-locks \
    --ghost-limit 64M --leave-stopped -o dump.log ${CRIU_DUMP:-} || { echo DUMP-FAIL; grep -E "Error|rror \(" $I/dump.log | head; exit 1; }
  T1=$(date +%s.%N); P=$(ip netns pids $NS | tr '\n' ' ')
  kill -9 $P; sleep 0.2; ip netns del $NS
  echo "dumped root $R in $(python3 -c "print(f'{$T1-$T0:.3f}')") s, image $(du -sm $I | cut -f1) MB, killed: $P" ;;
restore)
  N=$1; NS=bg-$N; I=/dev/shm/bg-games/$N.img
  ip netns add $NS; ip -n $NS link set lo up; T0=$(date +%s.%N)
  # private devpts in a private mount ns (spike 4): CRIU recreates ptys with A's index, which may be taken here
  unshare -m --propagation private bash -c "mount -t devpts -o newinstance,ptmxmode=0666,mode=620,gid=5 devpts /dev/pts && mount --bind /dev/pts/ptmx /dev/ptmx;
    nsenter --net=/run/netns/$NS criu restore -d -D $I --tcp-established --file-locks -o restore.log ${CRIU_RESTORE:-}" \
    || { echo RESTORE-FAIL; grep -E "Error|rror \(" $I/restore.log | head; exit 1; }
  T1=$(date +%s.%N); echo "restored in $(python3 -c "print(f'{$T1-$T0:.3f}')") s, root $(rootpid $NS)" ;;
kill) N=$1; ip netns pids bg-$N | xargs -r kill -9; ip netns del bg-$N 2>/dev/null; rm -rf /dev/shm/bg-games/$N /dev/shm/bg-games/$N.img ;;
esac
