#!/bin/bash
# Phase 2: CRIU-dump the headless Chrome tree in netns cA. Run as root. Args: work dir, image dir, extra criu flags...
W=$1; P=$2; shift 2
PID=$(pgrep -f "^[^ ]*/chrome (--headless=new )?--user-data-dir=$W/profile" | head -1)
rm -rf $P; mkdir -p $P
T0=$(date +%s.%N)
nsenter --net=/run/netns/cA criu dump -t $PID -D $P --tcp-established -o dump.log -v4 "$@"; RC=$?
T1=$(date +%s.%N)
echo "dump rc=$RC pid=$PID $(python3 -c "print(f'{$T1-$T0:.3f} s')") procs=$(ls $P/core-*.img 2>/dev/null | wc -l) image=$(du -sm $P | cut -f1) MB"
grep -E 'Error' $P/dump.log | head -8
