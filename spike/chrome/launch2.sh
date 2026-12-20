#!/bin/bash
# Phase 2: start the site in cS and a headless Chrome in cA (as the user, isolated HOME), log in, open tabs.
# Run as root. Args: work dir, chrome binary, extra chrome flags...
# NS / SITE_NS pick the netns of browser and site ("root" = none); SITE_IP the site address.
set -u
D=$(cd "$(dirname "$0")" && pwd); W=$1; CH=$2; shift 2; U=bodas; PORT=9124
NS=${NS:-cA}; SITE_NS=${SITE_NS:-cS}; SITE_IP=${SITE_IP:-10.88.0.1}
NSA=""; NSS=""; [ $NS = root ] || NSA="nsenter --net=/run/netns/$NS"; [ $SITE_NS = root ] || NSS="nsenter --net=/run/netns/$SITE_NS"
mkdir -p $W/home $W/tmp; chown -R $U $W
asu() { setpriv --reuid=$U --regid=$(id -g $U) --init-groups env -i HOME=$W/home TMPDIR=$W/tmp PATH=/usr/bin:/bin "$@"; }
$NSS setsid -f setpriv --reuid=$U --regid=$(id -g $U) --init-groups python3 $D/site.py $SITE_IP 9101 $W/site.log >$W/site.out 2>&1 </dev/null
# setsid -f: chrome's parent becomes init, so the dumped tree is chrome and its own children only
# IPCNS=1: own IPC namespace, so SysV shm (X MIT-SHM between Xvfb and Chrome) is dumpable by CRIU
IPC=""; [ ${IPCNS:-0} = 1 ] && IPC="unshare --ipc"
cd $W && $NSA $IPC setsid -f setpriv --reuid=$U --regid=$(id -g $U) --init-groups env -i HOME=$W/home TMPDIR=$W/tmp PATH=/usr/bin:/bin DBUS_SYSTEM_BUS_ADDRESS=unix:path=/nonexistent DBUS_SESSION_BUS_ADDRESS=disabled: \
  python3 -I $D/reaper.py $CH --headless=new --user-data-dir=$W/profile --password-store=basic --no-first-run --no-default-browser-check \
  --remote-debugging-port=$PORT "$@" about:blank >$W/chrome.log 2>&1 </dev/null
C="$NSA python3 $D/cdp.py $PORT"
$C wait 30 >/dev/null || { echo "chrome did not come up"; tail $W/chrome.log; exit 1; }
S=http://$SITE_IP:9101; TOKEN=$(head -c8 /dev/urandom | xxd -p); echo $TOKEN > $W/token
T=$($C open $S/login); sleep 1
$C eval $T "document.querySelector('[name=user]').value='alice'; document.querySelector('[name=pw]').value='hunter2'; document.forms[0].submit(); 1" >/dev/null; sleep 1
$C eval $T "localStorage.setItem('token','$TOKEN'); sessionStorage.setItem('st','s-$TOKEN'); document.getElementById('draft').value='draft-$TOKEN'; window.__live='live-$TOKEN'; 1" >/dev/null
for p in "app/inbox?x=1" "app/doc/42"; do $C open "$S/$p" >/dev/null; done; sleep 1
$C state > $W/stateA.json && echo "A: chrome up, logged in, token $TOKEN"
