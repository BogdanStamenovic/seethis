"""Test program: a subreaper with a double-forked grandchild (Chrome's crashpad shape).

Root sets PR_SET_CHILD_SUBREAPER, forks a child that forks the grandchild and exits, so the grandchild's
parent is the root. Every second each writes "N kind pid ppid host" to OUT; a move must keep the
grandchild's ppid == the root's pid (as both see them)."""
import ctypes, os, sys, time

out = sys.argv[1]
ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
if os.fork() == 0:
    if os.fork() == 0:
        kind = "grandchild"
    else:
        os._exit(0)
else:
    os.wait()
    kind = "root"
n = 0
while True:
    n += 1
    with open(f"{out}.{kind}", "a") as f:
        f.write(f"{n} {kind} {os.getpid()} {os.getppid()} {os.uname().nodename}\n")
    time.sleep(1)
