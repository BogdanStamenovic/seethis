#!/bin/bash
# Punch a direct UDP path home<->HOST (no relay), then put a host-to-host WireGuard link (wgL,
# 10.77.0.1 <-> 10.77.0.2) on the punched ports. Signaling (exchanging public endpoints) uses ssh.
# Usage (as your user, not root): link.sh HOST [home_port]. Tear down: link.sh HOST down
set -u
D=$(cd "$(dirname "$0")" && pwd); SP=$(dirname "$D"); PY=$SP/.venv/bin/python; H=$1; HP=${2:-41720}
if [ "$HP" = down ]; then sudo -n ip link del wgL 2>/dev/null; ssh $H 'sudo -n ip link del wgL 2>/dev/null'; echo "link down"; exit 0; fi
sudo -n ip link del wgL 2>/dev/null; ssh $H 'sudo -n ip link del wgL 2>/dev/null'
W=$(mktemp -d /tmp/seethis-link.XXXX); mkfifo $W/in; exec 7<>$W/in
$PY $SP/keys.py > $W/env; source $W/env
python3 -I $D/punch.py home-stun $HP 40 <$W/in >$W/home.log 2>&1 & HPID=$!
for k in $(seq 1 50); do grep -q HOME $W/home.log && break; sleep 0.1; done
HOME_EP=$(awk '/HOME/{print $2}' $W/home.log)
ssh $H "python3 -I $D/punch.py roam $HOME_EP 256 40" >$W/roam.log 2>&1 & RPID=$!
for k in $(seq 1 80); do grep -q ROAM $W/roam.log && break; sleep 0.1; done
awk '/ROAM/{print $2}' $W/roam.log >&7
wait $HPID; HOK=$?; wait $RPID; ROK=$?; exec 7>&-
cat $W/home.log $W/roam.log
[ $HOK = 0 ] && [ $ROK = 0 ] || { echo "punch failed"; exit 1; }
ROAM_EP=$(grep -o 'DIRECT with [0-9.:]*' $W/home.log | awk '{print $3}')
RPORT=$(grep -o 'local port [0-9]*' $W/roam.log | awk '{print $3}')
# the NAT mappings now exist for exactly these local ports: WireGuard takes them over at once
sudo -n ip link add wgL type wireguard && sudo -n $PY $SP/wgset.py wgL $PRIV_S $HP $PUB_A 10.77.0.2/32 $ROAM_EP \
  && sudo -n ip addr add 10.77.0.1/24 dev wgL && sudo -n ip link set wgL up
ssh $H "sudo -n ip link add wgL type wireguard && sudo -n $PY $SP/wgset.py wgL $PRIV_A $RPORT $PUB_S 10.77.0.1/32 $HOME_EP \
  && sudo -n ip addr add 10.77.0.2/24 dev wgL && sudo -n ip link set wgL up"
ping -c 5 -i 0.2 10.77.0.2 | tail -2
