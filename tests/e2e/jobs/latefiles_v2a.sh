#!/bin/bash
# core-98's late-files check, seethis-vm -> archserver (the only direction that can show missing files:
# the guest sees all of archserver's files, archserver sees none of the guest's).
# Run on archserver from a beam-core checkout that the batch rig has copied to the guest (E2E_B_DIR).
# Pass: send ok, result late_files.count >= 1, and the program keeps counting on archserver.
set -u
CORE=$PWD; G=${E2E_B_DIR:?run under vm.sh batch}; D=/home/bodas/bc-late
ssh seethis-vm "rm -rf $D; mkdir -p $D && cd $G && setsid -f python3 tests/beam/latefiles.py $D </dev/null >/dev/null 2>&1"
sleep 2
P=$(ssh seethis-vm "pgrep -f 'tests/beam/latefiles.py $D\$' | head -1")
[ -n "$P" ] || { echo "FAIL: latefiles did not start in the guest"; exit 1; }
echo "guest pid $P, count $(ssh seethis-vm "tail -1 $D/out.txt")"
OUT=$(ssh seethis-vm "cd $G && SEETHIS_REMOTE=$CORE/bin/seethis bin/seethis send archserver --pick tree:$P --yes --json" 2>/tmp/bg-late.err)
echo "$OUT" > /mnt/offload/bg-e2e-logs/latefiles-v2a.json
read -r OK CNT < <(echo "$OUT" | python3 -c "import json,sys;r=json.load(sys.stdin);print(r.get('ok'), (r.get('late_files') or {}).get('count', 0))")
echo "send ok=$OK late_files.count=$CNT"
sleep 1; a=$(tail -1 $D/out.txt 2>/dev/null); sleep 2; b=$(tail -1 $D/out.txt 2>/dev/null)
HP=$(pgrep -f "tests/beam/latefiles.py $D\$" | head -1)
echo "on archserver: pid ${HP:-none}, count $a -> $b"
rc=0
[ "$OK" = True ] || { echo "FAIL: send not ok: $(tail -3 /tmp/bg-late.err)"; rc=1; }
[ "${CNT:-0}" -ge 1 ] || { echo "FAIL: no late files reported"; rc=1; }
[ -n "$HP" ] && [ -n "$a" ] && [ -n "$b" ] && [ "$b" -gt "$a" ] || { echo "FAIL: not counting on archserver"; rc=1; }
# cleanup: only this program and its directory, on both sides
[ -n "$HP" ] && kill "$HP"; ssh seethis-vm "pkill -f 'tests/beam/latefiles.py $D\$'; rm -rf $D"; sleep 1; rm -rf "$D"
[ $rc = 0 ] && echo PASS
exit $rc
