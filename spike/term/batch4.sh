#!/bin/bash
# Run spike 4 several times and print one summary line per run (root). Args: "host holder [B_IP S_IP]" ...
cd "$(dirname "$0")"; L0=${LOGDIR:-/tmp/claude-1000/t4}; mkdir -p $L0; n=0
for cfg in "$@"; do set -- $cfg; n=$((n+1)); L=$L0/batch-$n-$1-$2.log
  env B_HOST=$1 HOLDER=$2 ${3:+B_IP=$3} ${4:+S_IP=$4} ./run4.sh > $L 2>&1
  echo "$cfg | dump $(grep -oP 'A: dump \K[0-9.]+' $L) xfer $(grep -oP 'transfer \K[0-9.]+' $L | tail -1) restore $(grep -oP 'B: restore \K[0-9.]+' $L) | restored/attached/replayed/remote/local $(grep -oP 'freeze -> \S+\s*: \K\S+' $L | tr '\n' ' ')| $(grep -oP 'RESULT: \K\w+' $L) | bytes $(grep -oP '\d+(?= encrypted)' $L | tr '\n' '+')"
done
