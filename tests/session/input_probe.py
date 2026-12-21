"""Where does keyboard input stop in a GUI session? Run as root on the machine that has the session.
Prints JSON: X focus and the top-level windows; then for XTest (what the games suite sends) and for RFB key
events (what a viewer sends): how many KeyPress/KeyRelease the server delivered to the focused window
(seen by a separate listening X client), and the game's player_x before/after (aliens, via gctl).

Usage: sudo -n python3 tests/session/input_probe.py SID [GCTL]
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from seethis import session as S, viewer as V  # noqa: E402

SID = sys.argv[1]
GCTL = sys.argv[2] if len(sys.argv) > 2 else "/home/bodas/data/seethis-wt/games/tests/e2e/games/gctl.py"
m = S.find(SID)
USER = m["user"]

# runs inside the session netns as the user, with the session's display
INNER = r'''
import json, sys, threading, time
from Xlib import X, XK, display
from Xlib.ext import xtest
mode = sys.argv[1]
d = display.Display()
root = d.screen().root
f = d.get_input_focus().focus
fid = getattr(f, "id", f)
tops = []
for w in root.query_tree().children:
    a = w.get_attributes()
    if a.map_state == X.IsViewable and not a.override_redirect:
        g = w.get_geometry()
        tops.append({"id": w.id, "class": w.get_wm_class(), "geom": [g.x, g.y, g.width, g.height]})
import os
out = {"focus": fid, "tops": tops,
       # which X server this connection reached: abstract X sockets are per netns, so a driver outside the
       # session's netns (or with a stale DISPLAY) would talk to another server or none
       "server": {"display": os.environ.get("DISPLAY"), "vendor": d.get_display_name() and d.display.info.vendor,
                  "release": d.display.info.release_number, "netns": os.readlink("/proc/self/ns/net")}}
target = d.create_resource_object("window", fid) if isinstance(fid, int) and fid > 1 else (
    d.create_resource_object("window", tops[-1]["id"]) if tops else None)
if mode == "listen" and target:
    target.change_attributes(event_mask=X.KeyPressMask | X.KeyReleaseMask)
    d.sync()
    print(json.dumps(out), flush=True)  # ready
    seen = []
    t0 = time.time()
    while time.time() - t0 < float(sys.argv[2]):
        while d.pending_events():
            e = d.next_event()
            if e.type in (X.KeyPress, X.KeyRelease):
                seen.append([("P" if e.type == X.KeyPress else "R"), e.detail, e.time])
        time.sleep(0.01)
    print(json.dumps({"seen": seen}), flush=True)
elif mode == "xtest":
    kc = d.keysym_to_keycode(XK.string_to_keysym("Right"))
    out["keycode_Right"] = kc
    xtest.fake_input(d, X.KeyPress, kc); d.sync(); time.sleep(0.4)
    xtest.fake_input(d, X.KeyRelease, kc); d.sync()
    print(json.dumps(out), flush=True)
else:
    print(json.dumps(out), flush=True)
'''


def inner(*args, wait=True):
    py = os.path.join(ROOT, ".venv", "bin", "python")
    argv = ["nsenter", f"--net=/proc/{m['pid']}/ns/net", "setpriv", f"--reuid={USER}", f"--regid={USER}",
            "--init-groups", "env", "-i", f"DISPLAY=:{m['display']}", py, "-I", "-c", INNER, *args]
    if wait:
        r = subprocess.run(argv, capture_output=True, text=True)
        return json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {"error": r.stderr[-500:]}
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def player_x():
    r = subprocess.run(["sudo", "-n", "-u", USER, "env", f"SEETHIS_BIN={ROOT}/bin/seethis", "python3", GCTL, "state",
                        "aliens", SID], capture_output=True, text=True, cwd="/tmp")
    try:
        return json.loads(r.stdout.strip().splitlines()[-1]).get("player_x")
    except (ValueError, IndexError):
        return None


def trial(name, send):
    lis = inner("listen", "2.5", wait=False)
    ready = lis.stdout.readline()
    x0 = player_x()
    send()
    time.sleep(0.6)
    x1 = player_x()
    seen = json.loads(lis.stdout.readline() or "{}").get("seen")
    lis.wait()
    return {"player_x": [x0, x1], "events_to_focus": seen, "listener": json.loads(ready) if ready.strip() else lis.stderr.read()[-300:]}


def rfb_right():
    c = V.RFB(m["vnc"])
    c.key(0xFF53, True); time.sleep(0.4); c.key(0xFF53, False)
    time.sleep(0.1); c.close()


res = {"host": os.uname().nodename, "state": inner("info")}
res["xtest"] = trial("xtest", lambda: res.__setitem__("xtest_send", inner("xtest")))
res["rfb"] = trial("rfb", rfb_right)
res["session_log_tail"] = subprocess.run(["sudo", "-n", "-u", USER, os.path.join(ROOT, "bin", "seethis"), "logs", SID],
                                         capture_output=True, text=True).stdout[-1200:]
print(json.dumps(res, indent=1))
