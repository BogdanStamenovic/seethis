"""seethis-wm, checked by program for several apps: the main window fills the display after start, after a
viewer resize (RFB SetDesktopSize, what gtk-vnc sends when its window is resized), after a move (local
CRIU cycle: dump, tear the session's plumbing down, recreate it from meta, restore), and after a resize
on the restored session. A fixed-size window (game) must instead stay at its own size, centered.

Usage: sudo -n SEETHIS_NS_PREFIX=bs python3 tests/session/wm_test.py [calc] [chrome] [aliens] [tk]
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)
from seethis import session as S, viewer as V  # noqa: E402
import _cycle as C  # noqa: E402

os.environ["SEETHIS_NO_VIEWER"] = "1"
IMG = "/dev/shm/bs-wm-img"
GAMES = os.path.expanduser(f"~{os.environ.get('SUDO_USER', '')}/.cache/seethis-games")
CASES = sys.argv[1:] or ["calc", "chrome", "aliens", "tk"]
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def probe(m):
    r = subprocess.run(["nsenter", f"--net=/proc/{m['pid']}/ns/net", "setpriv", f"--reuid={m['user']}",
                        f"--regid={m['user']}", "--init-groups", "env", "-i", f"DISPLAY=:{m['display']}",
                        f"HOME={m['home']}", os.path.join(ROOT, ".venv", "bin", "python"), "-I",
                        os.path.join(HERE, "wmprobe.py")], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else {"error": r.stderr}


def mains(p, want_class, fixed=None):
    # SDL marks its game window WM_TRANSIENT_FOR; for a fixed-size window that flag does not matter
    return [w for w in p.get("windows", []) if (fixed or not w["transient"]) and w["class"]
            and any(want_class.lower() in c.lower() for c in w["class"])]


def wait_window(m, want_class, timeout=40):
    p = {}
    for _ in range(timeout * 4):
        p = probe(m)
        if mains(p, want_class, True):
            return p
        time.sleep(0.25)
    return p


def fits(p, want_class, fixed, what):
    ws = mains(p, want_class, fixed)
    if not ws:
        check(False, f"{what}: a {want_class} window ({p})")
        return
    W, H = p["display"]
    x, y, w, h = ws[-1]["geom"]
    if fixed:
        ok = (x, y) == ((W - w) // 2, (H - h) // 2) and (w, h) == tuple(fixed)
        check(ok, f"{what}: fixed {fixed[0]}x{fixed[1]} window centered on {W}x{H} (got {w}x{h}+{x}+{y})")
    else:
        check((x, y, w, h) == (0, 0, W, H), f"{what}: window == display {W}x{H} (got {w}x{h}+{x}+{y})")


def resize(m, w, h):
    c = V.RFB(m["vnc"]); c.resize(w, h); time.sleep(0.3); c.close()
    for _ in range(40):
        p = probe(m)
        if p.get("display") == [w, h]:
            break
        time.sleep(0.25)
    time.sleep(1.0)  # the app redraws at the new size


def start(case):
    if case == "calc":
        return S.start(["gnome-calculator"], gui=True, dbus=True, name="bs-wm-calc", geometry="1024x700"), "calculator", None
    if case == "tk":
        return S.start(["python3", os.path.join(HERE, "tkstate.py")], gui=True, name="bs-wm-tk", geometry="1024x700"), "tk", None
    if case == "chrome":
        # as the user, like `seethis chrome` from a desktop: started as root (this test), Chrome died
        # within 8 s, started as the user it ran on
        r = subprocess.run(["sudo", "-n", "-u", os.environ["SUDO_USER"], os.path.join(ROOT, "bin", "seethis"),
                            "chrome", "--json", "--name", "bs-wm-chrome", "about:blank"],
                           capture_output=True, text=True, cwd="/tmp")
        return S.find(json.loads(r.stdout)["id"]), "chrome", None
    if case == "aliens":
        py = os.path.join(GAMES, "venv", "bin", "python")
        m = S.start([py, "-I", os.path.join(GAMES, "bin", "aliens_host.py")], gui=True, name="bs-wm-aliens",
                    geometry="800x600", env={"MESA_SHADER_CACHE_DISABLE": "true"})
        return m, "aliens", (640, 480)
    raise SystemExit(f"unknown case {case}")


for case in CASES:
    print(f"== {case}")
    m, cls, fixed = start(case)
    t0 = time.time()
    p = wait_window(m, cls)
    print(f"  window after {time.time() - t0:.1f} s; wm advertised: {p.get('wm')}")
    time.sleep(1.5)
    p = probe(m)
    fits(p, cls, fixed, "after start")
    resize(m, 1400, 900)
    fits(probe(m), cls, fixed, "after a viewer resize to 1400x900")
    # ---- move (local cycle, as in move_local.py)
    prov = S.SessionProvider()
    t = [x for x in prov.discover() if x.meta["id"] == m["id"]][0]
    check(t.movable, f"movable before the move ({t.why_not})")
    prov.pre_dump(t)
    subprocess.run(["rm", "-rf", IMG]); os.makedirs(IMG)
    r = C.dump(t, IMG)
    check(r.returncode == 0, "dump")
    if r.returncode:
        os.system(f"grep -E 'Error' {IMG}/dump.log | tail -5")
        S.teardown(m["id"]); continue
    S.teardown(m["id"]); time.sleep(0.3)
    meta = json.loads(json.dumps(t.meta))
    extra = prov.prepare_restore(meta)
    r = C.restore(t, extra, IMG)
    check(r.returncode == 0, "restore")
    subprocess.run(["rm", "-rf", IMG])
    if r.returncode:
        continue
    prov.post_restore(meta, t.root_pid)
    m = S.find(m["id"])
    time.sleep(1.0)
    fits(probe(m), cls, fixed, "after the move")
    resize(m, 1100, 760)
    fits(probe(m), cls, fixed, "after a viewer resize on the moved session")
    S.stop(m["id"])
    time.sleep(1)
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(0 if not fails else 1)
