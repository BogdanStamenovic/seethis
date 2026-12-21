#!/bin/bash
# start a Chrome session with the standard test tabs (video, YouTube, login+history, form); prints the session id
set -u; D=$(cd "$(dirname "$0")" && pwd); R=$D/../..; SITE=${SITE:-http://192.168.1.139:47301}; YT=${YT-https://www.youtube.com/watch?v=aqz-KE-bpKQ}
export SEETHIS_NS_PREFIX=${SEETHIS_NS_PREFIX:-bch}
J=$($R/bin/seethis chrome --name ${NAME:-bchrome} --json -- --autoplay-policy=no-user-gesture-required ${CHROME_EXTRA:-} $SITE/video)
ID=$(echo "$J" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])"); NS=$(echo "$J" | python3 -c "import json,sys; print(json.load(sys.stdin)['netns'])")
# record the profile dir as ours: cleanup deletes only listed dirs (bch_clean_profiles.py)
echo "$J" | python3 -c "import json,sys; print(next(a.split('=',1)[1].rsplit('/profile',1)[0] for a in json.load(sys.stdin)['cmd'] if a.startswith('--user-data-dir=')))" >> /dev/shm/bch-profiles.list
$D/proto/nspy $NS $D/proto/setup_tabs.py 9222 $SITE $YT >&2
sleep ${PLAY:-10}; echo $ID
