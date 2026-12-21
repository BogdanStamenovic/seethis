"""pygame aliens through a local move (dump, tear the session's plumbing down, recreate it, restore), to
chase two VM findings: the game ran ~6x too fast after a move, and input no longer moved the player.
Measures fps (frames over wall time, from the game's own probe) and whether input moves the player,
before and after; also strace's view of how the game loop waits, and X input focus.

Usage: sudo -n SEETHIS_NS_PREFIX=bs python3 tests/session/game_cycle.py [--strace]
Needs games-a7's harness (tests/e2e/games/gctl.py on beam-games) and ~/.cache/seethis-games.
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)
from seethis import session as S, viewer as V  # noqa: E402
import _cycle as C  # noqa: E402

USER = os.environ["SUDO_USER"]
GCTL = os.environ.get("GCTL", "/home/bodas/data/seethis-wt/games/tests/e2e/games/gctl.py")
IMG = "/dev/shm/bs-game-img"
STRACE = "--strace" in sys.argv
os.environ["SEETHIS_NO_VIEWER"] = "1"


def gctl(*a):
    r = subprocess.run(["sudo", "-n", "-u", USER, "env", f"SEETHIS_BIN={ROOT}/bin/seethis", "SEETHIS_NS_PREFIX=bs",
                        "python3", GCTL, *a], capture_output=True, text=True, cwd="/tmp")
    if r.returncode:
        raise SystemExit(f"gctl {a}: {r.stderr[-800:]}")
    return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}


def fps(sid, secs=3.0):
    a = gctl("state", "aliens", sid)
    time.sleep(secs)
    b = gctl("state", "aliens", sid)
    return round((b["frames"] - a["frames"]) / (b["wall"] - a["wall"]), 1), b


def moves(sid):
    """Does input reach the game? XTest via gctl, then RFB key events (what a viewer sends)."""
    out = {}
    x0 = gctl("state", "aliens", sid)["player_x"]
    gctl("drive", "aliens", sid, "right")
    out["xtest"] = (x0, gctl("state", "aliens", sid)["player_x"])
    m = S.find(sid)
    x0 = gctl("state", "aliens", sid)["player_x"]
    c = V.RFB(m["vnc"])
    c.key(0xFF53, True)  # Right
    time.sleep(0.8)
    c.key(0xFF53, False)
    c.close()
    out["rfb"] = (x0, gctl("state", "aliens", sid)["player_x"])
    return out


def focus(m):
    py = os.path.join(ROOT, ".venv", "bin", "python")
    code = ("from Xlib import display; d=display.Display(); f=d.get_input_focus().focus; "
            "print(getattr(f,'id',f), [ (w.id, w.get_wm_class()) for w in d.screen().root.query_tree().children "
            "if w.get_attributes().map_state==2 and not w.get_attributes().override_redirect])")
    r = subprocess.run(["nsenter", f"--net=/proc/{m['pid']}/ns/net", "setpriv", f"--reuid={USER}", f"--regid={USER}",
                        "--init-groups", "env", "-i", f"DISPLAY=:{m['display']}", py, "-I", "-c", code],
                       capture_output=True, text=True)
    return (r.stdout or r.stderr).strip()


def strace(pid, secs=2.0):
    if not STRACE:
        return None
    r = subprocess.run(["timeout", str(secs), "strace", "-f", "-c", "-e",
                        "trace=clock_nanosleep,nanosleep,poll,ppoll,select,pselect6,epoll_wait,futex", "-p", str(pid)],
                       capture_output=True, text=True)
    return "\n".join(l for l in r.stderr.splitlines() if l.strip() and not l.startswith("strace:"))[-900:]


g = gctl("start", "aliens")
sid = g["sid"]
m = S.find(sid)
gctl("drive", "aliens", sid, "play")
time.sleep(1)
f0, st0 = fps(sid)
print(f"session {sid}: before the move {f0} fps; clocks mono {st0['mono']:.1f} ticks {st0['ticks']}")
print("  input before:", moves(sid))
print("  focus before:", focus(m))
s0 = strace(st0["pid"])
if s0:
    print("  strace before:\n" + s0)

prov = S.SessionProvider()
t = [x for x in prov.discover() if x.meta["id"] == sid][0]
prov.pre_dump(t)
subprocess.run(["rm", "-rf", IMG]); os.makedirs(IMG)
r = C.dump(t, IMG)
print("dump rc", r.returncode)
S.teardown(sid); time.sleep(0.3)
meta = json.loads(json.dumps(t.meta))
extra = prov.prepare_restore(meta)
r = C.restore(t, extra, IMG)
print("restore rc", r.returncode)
subprocess.run(["rm", "-rf", IMG])
prov.post_restore(meta, t.root_pid)
m = S.find(sid)
time.sleep(1)
f1, st1 = fps(sid)
print(f"after the move {f1} fps; clocks mono {st1['mono']:.1f} ticks {st1['ticks']}; same pid {st1['pid'] == st0['pid']}")
print("  input after:", moves(sid))
print("  focus after:", focus(m))
s1 = strace(st1["pid"])
if s1:
    print("  strace after:\n" + s1)
S.stop(sid)
ok = f1 <= max(f0, 40) * 1.3
print("PASS" if ok else f"FAIL: {f0} -> {f1} fps")
