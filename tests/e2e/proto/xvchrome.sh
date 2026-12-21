#!/bin/bash
# Xvnc + headed Chrome in ONE tree (this shell forks Xvnc, then execs Chrome as subreaper), prototype for
# what the session runtime will do. Runs as the user, inside the session netns + a fresh IPC ns.
# args: DISPLAYNUM WORKDIR DEVTOOLSPORT URL...
set -u; N=$1; W=$2; PORT=$3; shift 3; D=$(cd "$(dirname "$0")" && pwd)
CH=${CHROME:-/home/bodas/data/seethis-wt/chrome/spike/chrome/bin/x159/opt/google/chrome/chrome}
mkdir -p $W/tmp $W/home
Xvnc :$N -geometry 1280x800 -depth 24 -SecurityTypes None -localhost -rfbport 5900 -nolisten tcp -extension GLX -rendernode /nonexistent >$W/xvnc.log 2>&1 </dev/null &
for i in $(seq 100); do [ -S /tmp/.X11-unix/X$N ] && break; sleep 0.05; done
export VK_DRIVER_FILES=/nonexistent.json VK_ICD_FILENAMES=/nonexistent.json DISPLAY=:$N HOME=$W/home TMPDIR=$W/tmp DBUS_SYSTEM_BUS_ADDRESS=unix:path=/nonexistent DBUS_SESSION_BUS_ADDRESS=disabled:
exec python3 -I /home/bodas/data/seethis-wt/chrome/spike/chrome/reaper.py $CH --user-data-dir=$W/profile --password-store=basic \
  --no-first-run --no-default-browser-check --no-sandbox --disable-gpu --ozone-platform=x11 \
  --autoplay-policy=no-user-gesture-required --remote-debugging-port=$PORT $XFLAGS "$@"
