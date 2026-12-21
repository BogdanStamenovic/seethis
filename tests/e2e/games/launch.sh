#!/bin/bash
# Inside a movable tree (run as the user, already in its own netns + IPC ns, as a child subreaper):
# start a private Xvnc, then exec the game so the game is the tree root's process and Xvnc its child.
#   launch.sh GAME WORKDIR DISPLAYNUM
# GAME: aliens | bsu | nethack. Writes WORKDIR/env with what the tests need (DISPLAY etc).
# GPU-free on purpose: Xvnc and the game must hold no /dev/dri or /dev/nvidia* fd, or CRIU cannot dump them.
#  - Xvnc opens the render node in vncDRI3Init and again through libEGL_nvidia in GLX init (strace -k);
#    -rendernode to nothing plus the Mesa EGL vendor and LIBGL_ALWAYS_SOFTWARE stop both.
#  - clients use Mesa llvmpipe through GLX (the same env).
# The X socket is abstract only (-nolisten unix): abstract sockets belong to the netns, so the display moves
# with the netns and cannot collide with a display number on the other machine.
set -u
GAME=$1; W=$2; DN=$3; G=${SEETHIS_GAMES:-$HOME/.cache/seethis-games}; D=$(cd "$(dirname "$0")" && pwd)
export __EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json LIBGL_ALWAYS_SOFTWARE=1 \
  __GLX_VENDOR_LIBRARY_NAME=mesa DBUS_SYSTEM_BUS_ADDRESS=unix:path=/nonexistent DBUS_SESSION_BUS_ADDRESS=disabled: \
  SDL_AUDIODRIVER=dummy ALSOFT_DRIVERS=null HOME=$W/home TMPDIR=$W/tmp
mkdir -p $W/home $W/tmp
if [ $GAME != nethack ]; then
  Xvnc :$DN -geometry ${GEOM:-1024x768} -depth 24 -rfbport ${RFBPORT:-0} -localhost -SecurityTypes None \
    -nolisten tcp -nolisten unix -rendernode /nonexistent >$W/xvnc.log 2>&1 </dev/null &
  for i in $(seq 100); do grep -q "Created VNC server" $W/xvnc.log 2>/dev/null && break; sleep 0.05; done
  export DISPLAY=:$DN
fi
echo "DISPLAY=:$DN" > $W/env
case $GAME in
  aliens) GAME_STATE=$W/state.json exec $G/venv/bin/python -I $D/aliens_host.py >$W/game.log 2>&1 ;;
  bsu) LD_LIBRARY_PATH=$G/root/usr/lib CHROMIUM_BSU_DATA=$G/root/usr/share/chromium-bsu/ \
       exec $G/root/usr/bin/chromium-bsu >$W/game.log 2>&1 ;;
  nethack)
    mkdir -p $W/hack /tmp/bg-nethack; cp -rn $G/root/var/games/nethack/. $W/hack/
    cp $G/root/etc/nethack/sysconf /tmp/bg-nethack/sysc   # read once at startup (fetch.sh patched the path)
    export NETHACKDIR=$W/hack HACKDIR=$W/hack TERM=xterm-256color LANG=C.UTF-8 \
      NETHACKOPTIONS='!tutorial,time,showexp,!autopickup,!legacy,!splash_screen,name:bg,role:Valkyrie,race:human,gender:female,align:neutral,pettype:none'
    # tmux holds the pty (spike 4: a tmux server inside the tree moves; clients attach afresh on B)
    tmux -S $W/tmux.sock -f /dev/null new-session -d -s game -x 80 -y 24 $G/root/usr/lib/nethack/nethack.bg
    exec sleep infinity ;;
  *) echo "unknown game $GAME"; exit 2 ;;
esac
