#!/bin/bash
# Kill phase-2 chrome/site by work-dir match on argv (anchored at argv[0]; never matches the calling shell).
W=$1; D=$(cd "$(dirname "$0")" && pwd)
pkill -9 -f "^[^ ]*/chrome (--headless=new )?--user-data-dir=$W/profile"
pkill -9 -f "^[^ ]*/chrome --type=.*--user-data-dir=$W/profile"
pkill -9 -f "^python3 $D/site.py "
for p in $(pgrep -f '^[^ ]*/chrome_crashpad_handler'); do grep -qz "$W" /proc/$p/cmdline 2>/dev/null && kill -9 $p; done
pkill -9 -f "^$D/bin/xvfb/usr/bin/Xvfb :137 "
true
