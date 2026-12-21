"""Test program: every 100 ms appends "MONOTONIC MONOTONIC_RAW BOOTTIME REALTIME HOST" to OUT (kept open,
so a move carries it). After a move the monotonic clocks must continue: no step backwards, and no step
forward larger than the freeze itself (REALTIME's step) + 1 s."""
import os, sys, time

out = open(sys.argv[1], "a", buffering=1)
C = (time.CLOCK_MONOTONIC, time.CLOCK_MONOTONIC_RAW, time.CLOCK_BOOTTIME, time.CLOCK_REALTIME)
while True:
    out.write(" ".join(f"{time.clock_gettime(c):.3f}" for c in C) + f" {os.uname().nodename}\n")
    time.sleep(0.1)
