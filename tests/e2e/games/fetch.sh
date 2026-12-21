#!/bin/bash
# Put the test games in user space at a fixed path (same path on every machine, so most files CRIU maps
# are identical on both ends and need not be shipped). Nothing is installed system-wide.
#   2D:       pygame-ce's "aliens" (shipped with pygame-ce, SDL2 software rendering)
#   OpenGL:   Chromium B.S.U. (Arch package, OpenGL 1.x via SDL2; runs on Mesa llvmpipe)
#   terminal: NetHack 5.0 (Arch package)
# Idempotent; rerun to update.
set -eu
G=${SEETHIS_GAMES:-$HOME/.cache/seethis-games}
M=https://fastly.mirror.pkgbuild.com/extra/os/x86_64
PKGS="freealut-1.1.0-10 ftgl-2.4.0-4 sdl2_image-2.8.12-3 chromium-bsu-0.9.16.1-4 nethack-5.0.0-2"
# sdl2_image 2.8.12-3 links libjxl.so.0.13; a box still on libjxl 0.12 gets 0.13 beside the games
[ -e /usr/lib/libjxl.so.0.13 ] || PKGS="$PKGS libjxl-0.13.0-1"
mkdir -p $G/pkgs $G/root
for p in $PKGS; do f=$G/pkgs/$p-x86_64.pkg.tar.zst
  if [ ! -s $f ]; then curl -fsSL -o $f.part $M/$p-x86_64.pkg.tar.zst; mv -f $f.part $f; fi
  if [ ! -e $G/root/.done-$p ]; then
    tar -C $G/root -xf $f --exclude=.PKGINFO --exclude=.BUILDINFO --exclude=.MTREE --exclude=.INSTALL; touch $G/root/.done-$p; fi
done
# NetHack reads a compiled-in /etc/nethack/sysconf at startup and refuses to run without it. Without a system
# install there is no /etc/nethack, so a copy of the binary gets a same-length path launch.sh fills in.
python3 - $G/root/usr/lib/nethack/nethack <<'PY'
import sys
b = open(sys.argv[1], "rb").read()
old, new = b"/etc/nethack/sysconf\0", b"/tmp/bg-nethack/sysc\0"
assert len(old) == len(new) and b.count(old) == 1, "sysconf path not found once"
# write beside and rename: a running nethack keeps its old inode ("Text file busy" otherwise)
open(sys.argv[1] + ".bg.new", "wb").write(b.replace(old, new))
PY
chmod +x $G/root/usr/lib/nethack/nethack.bg.new; cmp -s $G/root/usr/lib/nethack/nethack.bg.new $G/root/usr/lib/nethack/nethack.bg && rm $G/root/usr/lib/nethack/nethack.bg.new || mv -f $G/root/usr/lib/nethack/nethack.bg.new $G/root/usr/lib/nethack/nethack.bg
[ -x $G/venv/bin/python ] || uv venv -q -p /usr/bin/python3.14 $G/venv
uv pip install -q -p $G/venv/bin/python pygame-ce==2.5.8 python-xlib==0.33 pillow
# helpers that run inside the moved tree live beside the games (same path on both machines)
mkdir -p $G/bin; cp -f "$(dirname "$0")"/{aliens_host.py,gx.py,nethack.sh} $G/bin/
echo "games in $G"
