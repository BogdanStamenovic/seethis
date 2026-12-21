"""The viewer follows a GUI session: A -> this machine through `seethis send`, then checks by program
that a viewer window for it appeared on this machine's graphical session (a login, or a use-computer
virtual desktop when the box is headless), resizing it resizes the session display, sending it away
closes it, and `--no-view` opens none.

Run on B as the user, with A reachable by ssh and both on this checkout's path.
Usage: [A_DIR=A's checkout] python3 tests/session/view_follow.py A_HOST B_NAME_FROM_A [DESKTOP|none]
  e.g. on archserver: view_follow.py seethis-vm archserver agent
       on the laptop (real login, screen not driven):
       A_DIR=/home/bodas/data/seethis-wt/session view_follow.py archserver arch none
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
ADIR = os.environ.get("A_DIR", ROOT)  # A's checkout, when it is not at this checkout's path
from seethis import session as S, viewer as V  # noqa: E402

A, BNAME = sys.argv[1:3]
DESK = sys.argv[3] if len(sys.argv) > 3 else "agent"
# DESK "none": a real login (Bogdan's laptop). Nothing drives or reads that screen (no keys, clicks,
# screenshots, OCR); the window is checked through the viewer's own mapped stamp and the session's
# connected-viewer count instead, and the resize check is skipped.
REAL = DESK == "none"
fails, numbers = [], {}


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def uc(*args):
    r = subprocess.run(["use-computer", "--json", "--desktop", DESK, *args], capture_output=True, text=True, timeout=90)
    return json.loads(r.stdout) if r.stdout.strip().startswith(("{", "[")) else {"error": r.stderr}


def windows(title):
    if REAL:  # one connected viewer stands for "one window"
        try:
            n = S.viewers(S.find(sid))
        except LookupError:  # the session left this machine
            n = 0
        return [{"title": title, "active": True}] * n
    return [w for w in uc("windows").get("windows", []) if title in (w.get("title") or "")]


def send(src, dst, sid, extra=""):
    here, there = (ADIR, ROOT) if src else (ROOT, ADIR)
    cmd = (f"cd {here} && SEETHIS_REMOTE={there}/bin/seethis bin/seethis send {dst} --pick session:{sid} "
           f"--yes --json {extra}")
    r = subprocess.run(["ssh", src, cmd] if src else ["bash", "-c", cmd], capture_output=True, text=True)
    o = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {"ok": False, "error": r.stdout + r.stderr}
    o["stderr"] = r.stderr
    return o


def arrived(sid, t_send, gone=False, timeout=60):
    for _ in range(timeout * 10):
        m = S.find(sid)
        if m and m.get("restored_at", 0) > t_send:
            return m
        time.sleep(0.1)
    return None


def mapped(m, timeout=20):
    st = os.path.join(m["run_dir"], "viewer.mapped")
    for _ in range(timeout * 10):
        try:
            ts, size = open(st).read().split()
            return float(ts), size
        except (OSError, ValueError):
            time.sleep(0.1)
    return None


subprocess.run(["ssh", A, "sync; echo 3 | sudo -n tee /proc/sys/vm/drop_caches >/dev/null"], capture_output=True)
if not REAL:
    subprocess.run(["use-computer", "vd", "start", DESK], capture_output=True, timeout=120)  # no-op if up
found = V.desktop_env(os.environ["USER"])
check(found is not None, f"this machine has a graphical session for the viewer ({found and found['kind']})")
if not found:
    sys.exit(1)

r = subprocess.run(["ssh", A, f"cd ~ && python3 {ADIR}/src/seethis/session.py run --gui --json --name follow "
                    f"--geometry 1024x700 -- python3 {ADIR}/tests/session/tkstate.py"], capture_output=True, text=True)
m0 = json.loads(r.stdout)
sid, ip = m0["id"], m0["ns_ip"]
title = f"follow (seethis {sid})"
print(f"session {sid} on {A}")
time.sleep(2)
tok = json.loads(subprocess.run(["ssh", A, f"python3 {ADIR}/tests/session/probe.py {ip} 47201"],
                                capture_output=True, text=True).stdout)["state"]["token"]

# a fresh GNOME (the virtual desktop too) sits in the Activities overview, where windows are thumbnails
# and super+Up does nothing; a user's desktop in use is not in it
if not REAL:
    subprocess.run(["use-computer", "--desktop", DESK, "key", "Escape"], capture_output=True, timeout=60)

# ---- 1. A -> here: the window appears on its own
t_send = time.time()
o = send(A, BNAME, sid)
check(o.get("ok"), f"send {A} -> {BNAME} ok ({o.get('error') or ''})")
if not o.get("ok"):
    sys.exit(1)
m = arrived(sid, t_send)
check(m is not None, "session recorded here after the move")
mp = mapped(m) if m else None
check(mp is not None, "a viewer window was mapped here without anything typed")
if mp:
    numbers["arrival_to_mapped_s"] = round(mp[0] - m["restored_at"], 3)
    numbers["send_start_to_mapped_s"] = round(mp[0] - t_send, 3)
    numbers["freeze_to_running_s"] = o.get("freeze_to_running_s")
    check(mp[1] == "1024x700", f"viewer sized to the session display ({mp[1]})")
time.sleep(1)
ws = windows(title)
check(len(ws) == 1, f"exactly one window titled {title!r} on desktop {DESK} ({len(ws)})")
if not REAL:
    shot = uc("screenshot")
    txt = json.dumps(uc("ocr"))
    check(tok in txt, f"the app's own token {tok} is readable on the desktop (OCR of a screenshot)")
    print("  desktop screenshot:", shot.get("path"))

# ---- 2. resizing the window resizes the session display
before = V.RFB(m["vnc"]); size0 = (before.w, before.h); before.close()
print("  window:", json.dumps(ws[0]) if ws else None)
if REAL:
    ws = []  # no maximize on a real screen
if ws and not ws[0].get("active"):
    b = ws[0].get("box") or ws[0].get("bounds")
    if b:  # focus it by its title bar
        subprocess.run(["use-computer", "--desktop", DESK, "--screen", "click", str(b[0] + b[2] // 2), str(b[1] + 10)],
                       capture_output=True, timeout=60)
if ws:  # use-computer exposes no window-manager action; GNOME maximizes the focused window
    subprocess.run(["use-computer", "--desktop", DESK, "key", "super+Up"], capture_output=True, timeout=60)
size1 = size0
for _ in range(50):
    time.sleep(0.2)
    c = V.RFB(m["vnc"]); size1 = (c.w, c.h); c.close()
    if size1 != size0:
        break
numbers["display_before_after_maximize"] = f"{size0[0]}x{size0[1]} -> {size1[0]}x{size1[1]}"
check(REAL or size1 != size0 and size1[0] > size0[0], f"maximizing the viewer resized the session display ({numbers['display_before_after_maximize']})")
st = json.loads(subprocess.run(["python3", os.path.join(HERE, "probe.py"), ip, "47201"], capture_output=True, text=True).stdout)
check(st["state"]["token"] == tok, "app still the same after the resize")

# ---- 3. here -> A: this viewer closes, A (headless) prints how to view it
t_back = time.time()
o2 = send("", A, sid)
check(o2.get("ok"), f"send {BNAME} -> {A} ok ({o2.get('error') or ''})")
time.sleep(1.5)
check(not windows(title), "the viewer here closed when the session left")
hint_seen = "no graphical session here" in o2.get("stderr", "") or "ssh -L" in o2.get("stderr", "")
check(hint_seen, f"{A} has no display: the send printed how to view it")

# ---- 4. A -> here with --no-view: no window
t3 = time.time()
o3 = send(A, BNAME, sid, "--no-view")
check(o3.get("ok"), f"send {A} -> {BNAME} --no-view ok ({o3.get('error') or ''})")
m3 = arrived(sid, t3)
time.sleep(3)
check(m3 is not None and not os.path.exists(os.path.join(m3["run_dir"], "viewer.mapped")) and not windows(title),
      "--no-view: no viewer opened")

S.stop(sid) if S.find(sid) else None
print("numbers:", json.dumps(numbers))
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(0 if not fails else 1)
