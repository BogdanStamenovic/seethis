# Test workload: in-memory state (running sum, random token) written once per 0.2 s.
# Line: n sum token host. A correct move keeps n contiguous, sum == n(n+1)/2 and one token.
import os, sys, time, random
tok = random.getrandbits(64); n = 0; s = 0
out = open(sys.argv[1], "a", buffering=1)
while True:
    n += 1; s += n
    out.write(f"{n} {s} {tok:016x} {os.uname().nodename}\n")
    time.sleep(0.2)
