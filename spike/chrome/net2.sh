#!/bin/bash
# Phase 2 network: site in netns cS (10.88.0.1), browser in netns cA (10.88.0.2), joined by a veth pair.
# `net2.sh up` builds both; `net2.sh dev NS` (re)creates a device netns NS with 10.88.0.2 (the restore target);
# `net2.sh down` removes everything. 10.77/24 is taken by manager-27's wgL link; do not use it here.
set -u
case $1 in
up)  $0 down; ip netns add cS; ip -n cS link set lo up; ip -n cS link add cS0 type veth peer name cA0
     ip -n cS addr add 10.88.0.1/24 dev cS0; ip -n cS link set cS0 up; $0 dev cA ;;
dev) ip netns del $2 2>/dev/null; ip -n cS link del cS0 2>/dev/null; ip netns add $2; ip -n $2 link set lo up
     ip -n cS link add cS0 type veth peer name eth0 netns $2
     ip -n cS addr add 10.88.0.1/24 dev cS0; ip -n cS link set cS0 up
     ip -n $2 addr add 10.88.0.2/24 dev eth0; ip -n $2 link set eth0 up ;;
down) for n in cA cB cS; do ip netns del $n 2>/dev/null; done ;;
esac
