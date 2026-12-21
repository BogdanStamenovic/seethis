#!/bin/bash
# prototype netns with NAT to the real internet: ns.sh up|down NAME N  (inner 10.47.N.2, host 10.47.N.1)
set -u; A=$1; NS=$2; N=$3; H=${NS}h; I=${NS}n; D=$(cd "$(dirname "$0")" && pwd)
if [ $A = up ]; then
  ip netns add $NS; ip link add $H type veth peer name $I; ip link set $I netns $NS
  ip addr add 10.47.$N.1/30 dev $H; ip link set $H up
  ip -n $NS addr add 10.47.$N.2/30 dev $I; ip -n $NS link set $I up; ip -n $NS link set lo up
  ip -n $NS addr add 127.0.0.53/8 dev lo 2>/dev/null; ip -n $NS route add default via 10.47.$N.1
  iptables -t nat -A POSTROUTING -s 10.47.$N.0/30 -j MASQUERADE
  iptables -I FORWARD -i $H -j ACCEPT; iptables -I FORWARD -o $H -j ACCEPT
  setsid -f python3 $D/nsdns.py $NS >/dev/null 2>&1
else
  pkill -f "^python3 $D/nsdns.py $NS\$"; iptables -t nat -D POSTROUTING -s 10.47.$N.0/30 -j MASQUERADE
  iptables -D FORWARD -i $H -j ACCEPT; iptables -D FORWARD -o $H -j ACCEPT; ip link del $H 2>/dev/null; ip netns del $NS
fi
