"""A session after a rollback that restores it locally (mover.rollback's "kill + local criu restore"): the
tree comes back with new host pids in the netns it never left, and nothing on that path calls post_restore.
Session 80c4a3 then ran for hours while meta named a dead pid: stop/find/view said "no live session".

Does what that rollback does: pre_dump (sets the moving marker), dump, kill the tree, restore it into a
fresh pid namespace inside the same netns, then checks the session BEFORE the abort hook (find() must see
it by the netns already) and AFTER it (meta rewritten, marker gone): `seethis sessions`, find by id and by
the new pid, `seethis exec`, a screenshot over its VNC socket, and `seethis stop` ending the whole tree.

Usage: sudo -n SEETHIS_NS_PREFIX=bs python3 tests/session/rollback_relocate.py
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src")); sys.path.insert(0, HERE)
from seethis import session as S, viewer as V  # noqa: E402
import _cycle as C  # noqa: E402

USER = os.environ["SUDO_USER"]
SEETHIS = os.path.join(ROOT, "bin", "seethis")
IMG = "/dev/shm/bs-rbrel-img"
os.environ["SEETHIS_NO_VIEWER"] = "1"
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def as_user(*argv):
    r = subprocess.run(["sudo", "-n", "-u", USER, "env", "SEETHIS_NS_PREFIX=bs", "SEETHIS_NO_VIEWER=1", *argv],
                       capture_output=True, text=True, cwd="/tmp")
    return r.stdout.strip(), r.returncode


def cmd(pid):
    try:
        return open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode().strip()
    except OSError:
        return ""


def usable(label, sid, new_pid):
    out, _ = as_user(SEETHIS, "sessions")
    check(any(l.startswith(sid) and f" pid {new_pid} " in l for l in out.splitlines()),
          f"{label}: `seethis sessions` lists it at the live pid {new_pid}")
    try:
        check(S.find(sid)["pid"] == new_pid and S.find(str(new_pid))["id"] == sid, f"{label}: find() by id and by pid")
    except LookupError as e:
        check(False, f"{label}: find(): {e}")
    out, rc = as_user(SEETHIS, "exec", sid, "--", "sleep", "86403")
    ep = int(out.split()[-1]) if rc == 0 and out else None
    time.sleep(0.2)
    check(ep and cmd(ep) == "sleep 86403", f"{label}: `seethis exec` ({out or rc})")
    try:
        c = V.RFB(S.find(sid)["vnc"])
        fb = c.snapshot(); w, h = c.w, c.h; c.close()
        check(w > 0 and len(fb) == w * h * 4, f"{label}: screenshot over the session's VNC socket ({w}x{h})")
    except Exception as e:
        check(False, f"{label}: screenshot: {e}")


os.chdir("/tmp")
out, _ = as_user(SEETHIS, "run", "--json", "--name", "bs-rbrel", "--gui", "--no-wm", "--", "sleep", "86401")
m = json.loads(out)
sid, old = m["id"], m["pid"]
try:
    prov = S.SessionProvider()
    t = [x for x in prov.discover() if x.meta["id"] == sid][0]
    prov.pre_dump(t)
    check(os.path.exists(os.path.join(S.sess_dir(sid), "moving")), "pre_dump set the moving marker")
    subprocess.run(["rm", "-rf", IMG]); os.makedirs(IMG)
    check(C.dump(t, IMG).returncode == 0, "dump (tree killed by criu, netns kept, as in rollback)")
    meta = json.loads(json.dumps(t.meta))
    extra = {"netns": f"/run/netns/{meta['netns']}", **S.mount_spec(meta)}  # the netns was never removed
    r, hpid = C.restore_pidns(t, extra, IMG)
    subprocess.run(["rm", "-rf", IMG])
    check(r.returncode == 0 and hpid and hpid != old, f"local restore, new root pid {hpid} (was {old})")
    time.sleep(1)
    check(S.read_meta(sid)["pid"] == old and not S.alive(old), "meta still names the dead pid (the bug's state)")

    usable("before abort", sid, hpid)

    prov.abort(t)
    rec = S.read_meta(sid)
    check(rec["pid"] == hpid, f"abort rewrote meta pid ({rec['pid']})")
    check(not os.path.exists(os.path.join(S.sess_dir(sid), "moving")), "abort cleared the moving marker")
    usable("after abort", sid, hpid)

    tree = S.tree_pids(hpid)
    as_user(SEETHIS, "stop", sid)
    for _ in range(50):
        if not any(S.alive(p) for p in tree):
            break
        time.sleep(0.1)
    check(not any(S.alive(p) for p in tree), f"`seethis stop` ended the whole tree ({len(tree)} processes)")
finally:
    out, _ = as_user(SEETHIS, "sessions")
    if sid in out:
        as_user(SEETHIS, "stop", sid)
    time.sleep(1)
    if os.path.isdir(S.sess_dir(sid)):
        S.teardown(sid)
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(1 if fails else 0)
