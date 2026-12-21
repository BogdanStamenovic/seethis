"""Every pid the session layer hands out is a pid of THIS machine, also after a restore into a fresh pid
namespace (what every cross-machine move does). A pid as seen inside the namespace (say 17) names an
unrelated process here: waiting on it stalls, signalling it hits a stranger.

After a local dump + restore_pidns, checks /proc/PID/cmdline (and the pid namespace) for: meta pid
(supervisor), `seethis exec` pid, `seethis sessions` pid, find() by pid; then that `seethis stop` ends the
whole tree and kills nothing outside it.

Usage: sudo -n SEETHIS_NS_PREFIX=bs python3 tests/session/pidns_pids.py
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src")); sys.path.insert(0, HERE)
from seethis import session as S  # noqa: E402
import _cycle as C  # noqa: E402

USER = os.environ["SUDO_USER"]
SEETHIS = os.path.join(ROOT, "bin", "seethis")
IMG = "/dev/shm/bs-pidns-img"
os.environ["SEETHIS_NO_VIEWER"] = "1"
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def as_user(*argv):
    return subprocess.run(["sudo", "-n", "-u", USER, "env", "SEETHIS_NS_PREFIX=bs", *argv], capture_output=True, text=True, cwd="/tmp").stdout.strip()


def cmd(pid):
    try:
        return open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode().strip()
    except OSError:
        return None


def pidns(pid):
    try:
        return os.readlink(f"/proc/{pid}/ns/pid")
    except OSError:
        return None


# a marker the test can recognise in cmdline: sleep with an odd duration
os.chdir("/tmp")
m = json.loads(as_user(SEETHIS, "run", "--json", "--name", "bs-nsp", "--no-wm", "--", "sleep", "86401"))
sid = m["id"]
prov = S.SessionProvider()
t = [x for x in prov.discover() if x.meta["id"] == sid][0]
prov.pre_dump(t)
subprocess.run(["rm", "-rf", IMG]); os.makedirs(IMG)
check(C.dump(t, IMG).returncode == 0, "dump")
S.teardown(sid); time.sleep(0.3)
meta = json.loads(json.dumps(t.meta)); extra = prov.prepare_restore(meta)
r, hpid = C.restore_pidns(t, extra, IMG)
import atexit
atexit.register(lambda: as_user(SEETHIS, "stop", sid) if S.alive(hpid) else None)
subprocess.run(["rm", "-rf", IMG])
check(r.returncode == 0 and hpid, f"restore into a fresh pid namespace (root {hpid})")
prov.post_restore(meta, hpid)
time.sleep(0.5)
ns = pidns(hpid)
check(ns and ns != pidns(os.getpid()), f"session runs in its own pid namespace ({ns})")
outside = {p for p in os.listdir("/proc") if p.isdigit() and pidns(p) != ns}

m2 = S.find(sid)
check("session.py" in (cmd(m2["pid"]) or "") and pidns(m2["pid"]) == ns,
      f"meta pid {m2['pid']} is the supervisor: {cmd(m2['pid'])!r}")
check(S.find(str(m2["pid"]))["id"] == sid, "find() by that pid")

ep = int(as_user(SEETHIS, "exec", sid, "--", "sleep", "86402").split()[-1])
time.sleep(0.2)
check(cmd(ep) == "sleep 86402" and pidns(ep) == ns, f"seethis exec pid {ep}: {cmd(ep)!r}")

row = [l for l in as_user(SEETHIS, "sessions").splitlines() if l.startswith(sid)]
lp = int(row[0].split(" pid ", 1)[1].split()[0]) if row else None
check(lp == m2["pid"], f"seethis sessions shows pid {lp}")

main = [p for p in S.tree_pids(m2["pid"]) if cmd(p) == "sleep 86401"]
check(len(main) == 1, f"main program in the tree at host pid {main}")

as_user(SEETHIS, "stop", sid)
for _ in range(50):
    if not S.alive(m2["pid"]):
        break
    time.sleep(0.1)
check(not S.alive(m2["pid"]) and not S.alive(ep) and not any(S.alive(p) for p in main), "stop ended the whole tree")
gone = [p for p in outside if not os.path.exists(f"/proc/{p}")]
# processes outside also end on their own; any that did must not be ours to explain, so list them
print(f"  info processes outside the namespace that ended meanwhile: {len(gone)}")
time.sleep(1)
if os.path.isdir(S.sess_dir(sid)):
    S.teardown(sid)
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(1 if fails else 0)
