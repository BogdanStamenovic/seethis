"""`seethis stop` leaves nothing behind by the time it returns: no record, no netns, no helper. Checked for a
plain session and for one restored into a fresh pid namespace (what B runs after every move). The suite
runs `seethis gc` right after a stop; before this, stop only asked the supervisor to end and the helper
removed the rest ~10 s after the netns emptied, so gc saw a half-alive session (batch 9: da5024, 084682).

Usage: sudo -n SEETHIS_NS_PREFIX=bs python3 tests/session/stop_clean.py
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src")); sys.path.insert(0, HERE)
from seethis import session as S  # noqa: E402
import _cycle as C  # noqa: E402

USER = os.environ["SUDO_USER"]
SEETHIS = os.path.join(ROOT, "bin", "seethis")
os.environ["SEETHIS_NO_VIEWER"] = "1"
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def as_user(*argv):
    r = subprocess.run(["sudo", "-n", "-u", USER, "env", "SEETHIS_NS_PREFIX=bs", "SEETHIS_NO_VIEWER=1", *argv],
                       capture_output=True, text=True, cwd="/tmp")
    return r.stdout.strip(), r.stderr.strip(), r.returncode


def start():
    out, err, _ = as_user(SEETHIS, "run", "--json", "--gui", "--name", "bs-stopc", "--", "sleep", "86405")
    return json.loads(out)


def stopped_clean(label, m):
    hp = m.get("helper_pid") or (S.read_meta(m["id"]) or {}).get("helper_pid")
    tree = S.tree_pids(S.find(m["id"])["pid"])
    t0 = time.time()
    _, err, rc = as_user(SEETHIS, "stop", m["id"])
    dt = round(time.time() - t0, 2)
    check(rc == 0 and not err, f"{label}: stop returned in {dt} s ({err or 'quiet'})")
    check(not any(S.alive(p) for p in tree), f"{label}: the whole tree ({len(tree)} processes) is gone")
    check(not os.path.isdir(S.sess_dir(m["id"])), f"{label}: record and run dir removed")
    check(not os.path.exists(f"/run/netns/{m['netns']}"), f"{label}: netns {m['netns']} removed")
    check(not (hp and S.is_helper(hp, m["id"])), f"{label}: helper {hp} ended")


try:
    m = start()
    stopped_clean("plain", m)

    m = start()
    sid = m["id"]
    prov = S.SessionProvider()
    t = [x for x in prov.discover() if x.meta["id"] == sid][0]
    prov.pre_dump(t)
    img = "/dev/shm/bs-stopc"
    subprocess.run(["rm", "-rf", img]); os.makedirs(img)
    C.dump(t, img); S.teardown(sid); time.sleep(0.3)  # as on B: fresh plumbing from prepare_restore
    meta = json.loads(json.dumps(t.meta))
    extra = prov.prepare_restore(meta)
    r, hpid = C.restore_pidns(t, extra, img)
    subprocess.run(["rm", "-rf", img])
    prov.post_restore(meta, hpid)
    time.sleep(1)
    check(r.returncode == 0 and S.find(sid)["pid"] == hpid, f"restored into a fresh pid ns (root {hpid})")
    stopped_clean("restored", S.read_meta(sid))
finally:
    for m in S.all_meta():
        if m.get("name") == "bs-stopc":
            as_user(SEETHIS, "stop", m["id"])
            if os.path.isdir(S.sess_dir(m["id"])):
                S.teardown(m["id"])
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(1 if fails else 0)
