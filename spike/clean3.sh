#!/bin/bash
# Reset both ends after a failed spike-3 run. Patterns are anchored at argv[0] so they never match the shell that ran this (an unanchored one killed it three times).
pkill -9 -f '^/bin/bash \./run3\.sh'; pkill -9 -f '^/usr/bin/sshd -f .*work3'; pkill -9 -f '^ssh -n -T -i .*work3'
for n in sA sS; do ip netns del $n 2>/dev/null; done; ip link del wgS 2>/dev/null; ip link del wgA 2>/dev/null; rm -rf /dev/shm/seethis-pkg
sudo -u ${SUDO_USER:-bodas} ssh ${B_HOST:-arch} "sudo -n pkill -9 -f '^/bin/bash /home/bodas/data/seethis/spike/b3'; sudo -n pkill -9 -f '^/home/bodas/data/seethis/spike/.venv/bin/python /home/bodas/data/seethis/spike/beam'; sudo -n ip netns del sB 2>/dev/null; sudo -n ip link del wgB 2>/dev/null; sudo -n rm -rf /dev/shm/seethis-pkg /dev/shm/seethis-pkg.ready"
