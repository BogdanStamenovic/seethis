# Test workload: keeps creating a new file in DIR and holding it open, so some file is always opened
# after a move's plan was made. Line per step: n
import os, sys, time
d = sys.argv[1]; out = open(os.path.join(d, "out.txt"), "a", buffering=1); held = []
n = 0
while True:
    n += 1
    f = open(os.path.join(d, f"late-{n}.bin"), "w+b"); f.write(os.urandom(4096)); f.flush(); held.append(f)
    out.write(f"{n}\n"); time.sleep(0.05)
