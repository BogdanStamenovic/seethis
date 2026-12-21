"""Merge gate for the protection-key restore (manager-27): an ordinary program that never calls pkey_alloc
must be recorded as holding NO keys. Starts aliens (pygame, no pkeys) in a session, stops its tree, asks
rootops which keys each process holds, resumes it, stops the session. Also reports which keys the
memory maps actually use (smaps ProtectionKey), as the ground truth.

c049a57 read key 15 as held by every process, so every move failed. Cause (core-98, b729fc0; checked: a
SIGSTOPped process is handed all of 1-15): on a group-stopped task the first injected step only reported
the pending stop, so one of the 15 pkey_allocs never ran and the last key looked taken. Not the kernel.

Usage (root): sudo -n python3 tests/session/pkeys_aliens.py [ROOTOPS_PY]
  ROOTOPS_PY: a rootops.py to test (default: this checkout's src/seethis/beam/rootops.py)
Exit 0 = no process recorded with a key; 1 = some were; 2 = rootops has no pkeys_held (nothing to test).
"""
import importlib.util, json, os, signal, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from seethis import session as S  # noqa: E402

RO = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src", "seethis", "beam", "rootops.py")
GCTL = os.environ.get("GCTL", "/home/bodas/data/seethis-wt/games/tests/e2e/games/gctl.py")
USER = os.environ["SUDO_USER"]
spec = importlib.util.spec_from_file_location("rootops_under_test", RO)
ro = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ro)
if not hasattr(ro, "pkeys_held"):
    print(f"{RO} has no pkeys_held: nothing to test")
    sys.exit(2)


def gctl(*a):
    r = subprocess.run(["sudo", "-n", "-u", USER, "env", f"SEETHIS_BIN={ROOT}/bin/seethis", "SEETHIS_NS_PREFIX=bs",
                        "python3", GCTL, *a], capture_output=True, text=True, cwd="/tmp")
    return r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""


def used_keys(pid):
    keys = set()
    for line in open(f"/proc/{pid}/smaps"):
        if line.startswith("ProtectionKey:"):
            keys.add(int(line.split()[1]))
    return sorted(keys)


sid = json.loads(gctl("start", "aliens"))["sid"]
bad = {}
try:
    time.sleep(1)
    pids = S.tree_pids(S.find(sid)["pid"])
    for p in pids:
        os.kill(p, signal.SIGSTOP)
    time.sleep(0.2)
    try:
        for p in pids:
            held = ro.pkeys_held(p)
            comm = open(f"/proc/{p}/comm").read().strip()
            print(f"  {p:>8} {comm:<12} recorded {held}  used in smaps {used_keys(p)}")
            if held:
                bad[p] = held
    finally:
        for p in pids:
            os.kill(p, signal.SIGCONT)
finally:
    gctl("stop", sid)
print("PASS: no keys recorded for a program that never allocates one" if not bad else f"FAIL: recorded {bad}")
sys.exit(1 if bad else 0)
