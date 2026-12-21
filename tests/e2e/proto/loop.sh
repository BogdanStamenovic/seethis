#!/bin/bash
# one local dump/restore round of a Chrome with one tab ($URL), extra chrome flags in $XFLAGS. prints the verdict
set -u; D=/home/bodas/data/seethis-wt/chrome/tests/e2e/proto; W=/dev/shm/bch-p1; I=/dev/shm/bch-img; URL=${URL:-http://192.168.1.139:47301/video}
sudo -n kill -9 $(pgrep -f "user-data-dir=$W/profile") $(pgrep -f "^Xvnc :47 ") 2>/dev/null; rm -f /tmp/.X11-unix/X47; sleep 0.3
sudo -n rm -rf $W $I; mkdir -p $W $I
sudo -n nsenter --net=/run/netns/bchp unshare --ipc setsid -f setpriv --reuid=bodas --regid=bodas --init-groups env -i PATH=/usr/bin:/bin XFLAGS="${XFLAGS:-}" $D/xvchrome.sh 47 $W 47322 "$URL" >$W/chrome.log 2>&1 </dev/null
sleep ${PLAY:-6}
E='[(document.querySelector("video")||{}).currentTime, (document.querySelector("video")||{}).paused]'
echo "before: $($D/nspy bchp -c "from seethis.adapters import cdp; import json; print(json.dumps(cdp.evaluate(47322, cdp.pages(47322)[0]['id'], '$E')))")"
PID=$(pgrep -f "^/home/bodas/data/seethis-wt/chrome/spike/chrome/bin/x159/opt/google/chrome/chrome --user-data-dir=$W/profile")
sudo -n nsenter --net=/run/netns/bchp criu dump -t $PID -D $I --tcp-established --network-lock skip --file-locks --ghost-limit 64M --skip-in-flight -o dump.log || { sudo grep Error $I/dump.log; exit 1; }
rm -f /tmp/.X11-unix/X47
sudo -n nsenter --net=/run/netns/bchp criu restore -d -D $I --tcp-close --file-locks -o restore.log || { sudo grep Error $I/restore.log; exit 1; }
for k in 1 2; do sleep 2; echo "after$k: $(timeout 20 $D/nspy bchp -c "from seethis.adapters import cdp; import json; print(json.dumps(cdp.evaluate(47322, cdp.pages(47322)[0]['id'], '$E', tries=3)))" 2>&1 | tail -1)"; done
