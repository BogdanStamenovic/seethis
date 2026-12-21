"""Opt-in launchers, checked by program: `seethis launcher add` writes valid entries without touching any
existing launcher; `gio launch` of one on a graphical session (a use-computer virtual desktop here) starts
the app in a movable session whose window appears there; `remove` deletes only seethis's own files.

Usage: python3 tests/session/launcher_test.py [APP] [DESKTOP]   (default org.gnome.Calculator, agent)
Chrome's entry is generated and validated but not launched (RAM on archserver)."""
import hashlib, json, os, subprocess, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from seethis import session as S, viewer as V, launcher as L  # noqa: E402

APP = sys.argv[1] if len(sys.argv) > 1 else "org.gnome.Calculator"
DESK = sys.argv[2] if len(sys.argv) > 2 else "agent"
SEETHIS = os.path.join(ROOT, "bin", "seethis")
ENV = dict(os.environ, PATH=os.path.join(ROOT, "bin") + ":" + os.environ["PATH"])  # entries call this checkout
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def snapshot():
    out = {}
    for d in L.data_dirs():
        a = os.path.join(d, "applications")
        if os.path.isdir(a):
            for fn in os.listdir(a):
                p = os.path.join(a, fn)
                if fn.endswith(".desktop") and os.path.isfile(p) and not fn.startswith("seethis-"):
                    out[p] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    return out


def sl(*a, env=ENV):
    return subprocess.run([SEETHIS, *a], capture_output=True, text=True, env=env)


before = snapshot()
slug = L.slug_of(APP)
r1, r2 = sl("launcher", "add", APP, "--json"), sl("launcher", "add", "google-chrome", "--json")
check(r1.returncode == 0 and r2.returncode == 0, f"launcher add {APP} and google-chrome ({r1.stderr.strip()}{r2.stderr.strip()})")
a1, a2 = json.loads(r1.stdout), json.loads(r2.stdout)
check(a2["kind"] == "chrome", "google-chrome goes through the chrome adapter")
for a in (a1, a2):
    v = subprocess.run(["desktop-file-validate", a["file"]], capture_output=True, text=True)
    check(v.returncode == 0 and not v.stdout.strip(), f"desktop-file-validate {os.path.basename(a['file'])} {v.stdout.strip()}")
    e = L.read_entry(a["file"])
    check(not any(k in e for k in ("MimeType", "DBusActivatable", "Actions")), f"{a['slug']}: no MimeType/DBusActivatable/Actions")
    check(e["Name"].endswith("(movable)") and " launcher start " in e["Exec"], f"{a['slug']}: name and Exec ({e['Exec']})")
check(snapshot() == before, f"no existing launcher changed ({len(before)} hashed)")
lst = json.loads(sl("launcher", "list", "--json").stdout)
check({x["slug"] for x in lst} >= {slug, "google-chrome"}, "launcher list shows both")

# ---- launch it on the graphical session, as a click in the app grid would
subprocess.run(["use-computer", "vd", "start", DESK], capture_output=True, timeout=120)
found = V.desktop_env(os.environ["USER"])
check(found is not None, f"graphical session to launch on ({found and found['kind']})")
denv = dict(ENV, **found["env"]) if found else ENV
denv.pop("DISPLAY", None)
known = {m["id"] for m in S.all_meta()}
t0 = time.time()
launch = subprocess.Popen(["gio", "launch", a1["file"]], env=denv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
m = None
for _ in range(300):
    new = [x for x in S.all_meta() if x["id"] not in known and x.get("name") == slug]
    if new and new[0].get("pid"):
        m = new[0]
        break
    time.sleep(0.1)
check(m is not None, f"gio launch started a session named {slug}")
if m:
    print(f"  session {m['id']} after {time.time() - t0:.2f} s")
    title = f"{slug} (seethis {m['id']})"
    win = []
    for _ in range(100):
        r = subprocess.run(["use-computer", "--json", "--desktop", DESK, "windows"], capture_output=True, text=True)
        win = [w for w in json.loads(r.stdout or "{}").get("windows", []) if w.get("title") == title]
        if win:
            break
        time.sleep(0.3)
    check(bool(win), f"its window {title!r} is on desktop {DESK} ({time.time() - t0:.2f} s after the launch)")
    time.sleep(3)
    c = V.RFB(m["vnc"]); fb = c.snapshot(); c.close()
    check(len(set(fb[i:i + 4] for i in range(0, len(fb), 4 * 97))) > 8, "the session display shows an app (more than a blank screen)")
    t = json.loads(subprocess.run([SEETHIS, "list", "--json"], capture_output=True, text=True, env=ENV).stdout or "[]")
    t = t if isinstance(t, list) else t.get("targets", [])
    mine = [x for x in t if m["id"] in json.dumps(x)]
    check(bool(mine) and mine[0].get("movable"), f"seethis list: the session is movable ({mine[0].get('why_not') if mine else 'not listed'})")
    shot = subprocess.run(["use-computer", "--json", "--desktop", DESK, "screenshot"], capture_output=True, text=True)
    print("  desktop screenshot:", (json.loads(shot.stdout or "{}") or {}).get("path"))
    S.stop(m["id"])
launch.wait(timeout=30)

# ---- remove: ours only
for s in (slug, "google-chrome"):
    check(sl("launcher", "remove", s).returncode == 0 and not os.path.exists(L.path_for(s)), f"launcher remove {s}")
with tempfile.TemporaryDirectory(prefix="bs-launch.") as d:
    os.makedirs(os.path.join(d, "applications"))
    foreign = os.path.join(d, "applications", "seethis-foreign.desktop")
    open(foreign, "w").write("[Desktop Entry]\nType=Application\nName=x\nExec=true\n")
    r = sl("launcher", "remove", "foreign", env=dict(ENV, XDG_DATA_HOME=d))
    check(r.returncode != 0 and os.path.exists(foreign), "remove refuses a seethis-*.desktop it did not write")
check(snapshot() == before, "still no existing launcher changed")
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(0 if not fails else 1)
