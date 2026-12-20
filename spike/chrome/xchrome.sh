#!/bin/bash
# Xvfb + a headed (X11) Chrome in ONE process tree: this shell forks Xvfb and then execs Chrome, so Chrome
# (the CRIU dump root) is Xvfb's parent and the X server is frozen together with its only client.
# -extension GLX: with GLX, Xvfb (Mesa) opens /dev/dri/renderD128, a GPU device fd CRIU cannot dump.
# Used in place of the chrome binary by launch2.sh; drops launch2's --headless=new.
D=$(cd "$(dirname "$0")" && pwd); DISP=${XDISP:-137}
CH=${XCHROME:-$D/bin/x159/opt/google/chrome/chrome}
$D/bin/xvfb/usr/bin/Xvfb :$DISP -screen 0 1280x800x24 -nolisten tcp -nolisten local -extension GLX >$TMPDIR/xvfb.log 2>&1 </dev/null &
for i in $(seq 100); do [ -S /tmp/.X11-unix/X$DISP ] && break; sleep 0.05; done
args=(); for a in "$@"; do [ "$a" = --headless=new ] || args+=("$a"); done
DISPLAY=:$DISP exec $CH "${args[@]}" --ozone-platform=x11
