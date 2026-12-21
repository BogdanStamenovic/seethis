# Test workload for a program started in an ordinary terminal: counter state in memory, a tick
# on the terminal every 0.2 s, and every line typed to it is echoed back and logged ("got LINE").
import os, sys, time, random, select
tok = random.getrandbits(64); n = 0; s = 0
out = open(sys.argv[1], "a", buffering=1)
while True:
    n += 1; s += n
    out.write(f"{n} {s} {tok:016x} {os.uname().nodename}\n")
    print(f"tick {n} on {os.uname().nodename}", flush=True)
    r, _, _ = select.select([sys.stdin], [], [], 0.2)
    if r:
        line = sys.stdin.readline().strip()
        out.write(f"got {line}\n")
        print(f"got {line}", flush=True)
