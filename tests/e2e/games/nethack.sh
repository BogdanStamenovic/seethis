#!/bin/bash
# NetHack inside a seethis session: a tmux server in the tree holds the pty (spike 4), this shell stays as
# the session's main process. Attach from outside with: tmux -S $XDG_RUNTIME_DIR/nh.sock attach
G=${SEETHIS_GAMES:-$HOME/.cache/seethis-games}; W=${XDG_RUNTIME_DIR:-/tmp}/nethack
mkdir -p $W /tmp/bg-nethack; cp -rn $G/root/var/games/nethack/. $W/
cp $G/root/etc/nethack/sysconf /tmp/bg-nethack/sysc   # read once at startup (fetch.sh patched the path)
export NETHACKDIR=$W HACKDIR=$W TERM=xterm-256color LANG=C.UTF-8 \
  NETHACKOPTIONS='!tutorial,time,showexp,!autopickup,!legacy,!splash_screen,name:bg,role:Valkyrie,race:human,gender:female,align:neutral,pettype:none'
tmux -S ${XDG_RUNTIME_DIR:-/tmp}/nh.sock -f /dev/null new-session -d -s game -x 80 -y 24 $G/root/usr/lib/nethack/nethack.bg
exec sleep infinity
