#!/usr/bin/env python3
"""chrome-carry through the real CLI (`seethis send HOST --pick chrome-carry:PID`), for the e2e runner.
  chrome_carry_ctl.py start SITE     on A: test keyring + display + NORMAL Chrome (sandbox on) with the test tabs;
                                     prints {"pid", "pick", "root", "state"} and leaves it running
  chrome_carry_ctl.py find           on B: the newest carried Chrome: {"kind": "session"|"desktop", "sid"|"port"}
  chrome_carry_ctl.py snap           on B: page state of that Chrome (capture_all) + a server login check
  chrome_carry_ctl.py clean          on either: stop test keyrings/displays/Chromes/sessions this script made
Only TEST profiles and TEST keyrings (private D-Bus + gnome-keyring in a temp HOME); never the user's own.
"""
import json, os, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
sys.path.insert(0, HERE)
from seethis.adapters import cdp, chrome  # noqa: E402
from chrome_carry_test import keyring_up, DISP, PORT_A  # noqa: E402

STATE = os.path.join(chrome.STATE_ROOT, "carry-test.json")


def load():
    try:
        return json.load(open(STATE))
    except (OSError, ValueError):
        return {"procs": [], "roots": []}


def save(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(st, open(STATE, "w"))


def start(site):
    st = load()
    root = f"/dev/shm/bch-carryA-{os.getpid()}"
    os.makedirs(root)
    st["roots"].append(root)
    env, kp = keyring_up(root)
    st["procs"] += kp
    x = subprocess.Popen(["Xvnc", f":{DISP}", "-geometry", "1280x800", "-depth", "24", "-SecurityTypes", "None",
                          "-rfbport", "-1", "-rfbunixpath", os.path.join(root, "vnc"), "-nolisten", "tcp"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    st["procs"].append(x.pid)
    time.sleep(1.5)
    prof = os.path.join(root, "profile")
    ch = subprocess.Popen([chrome.chrome_binary(), f"--user-data-dir={prof}", "--password-store=gnome-libsecret",
                           "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={PORT_A}",
                           "--ozone-platform=x11", "--autoplay-policy=no-user-gesture-required", site + "/video"],
                          stdout=open(os.path.join(root, "chromeA.log"), "w"), stderr=subprocess.STDOUT,
                          env=dict(env, DISPLAY=f":{DISP}"), start_new_session=True)
    st["procs"].append(ch.pid)
    save(st)
    P = PORT_A
    assert cdp.wait_up(P, 30), "chrome A did not come up"
    first = cdp.pages(P)[0]["id"]
    t = cdp.open_tab(P, site + "/login?user=alice"); time.sleep(0.8)
    for n in (1, 2, 3):
        cdp.evaluate(P, t, f"location.href='{site}/page/{n}'; 1"); time.sleep(0.6)
    cdp.evaluate(P, t, "history.back(); 1"); time.sleep(0.6)
    cdp.evaluate(P, t, "window.scrollTo(0, 800); 1")
    f = cdp.open_tab(P, site + "/form"); time.sleep(0.8)
    cdp.evaluate(P, f, """document.getElementById('name').value='Ana Petrović'; document.getElementById('email').value='ana@example.org';
      document.getElementById('notes').value='carried\\nline two'; document.getElementById('size').value='XL';
      document.getElementById('terms').checked=true; document.getElementById('pay_card').checked=true;
      document.getElementById('rich').innerHTML='<i>rich</i> text'; window.scrollTo(0, 300);
      const n=document.getElementById('name'); n.focus({preventScroll:true}); n.setSelectionRange(2,6); 1""")
    b = cdp.browser(P); b.call("Target.activateTarget", targetId=first); b.close()
    time.sleep(6)
    state = chrome.capture_all(P)
    print(json.dumps({"pid": ch.pid, "pick": f"chrome-carry:{ch.pid}", "root": root, "state": state}))


def find():
    from seethis import session
    best = None
    for m in session.all_meta():
        prof = (m.get("env") or {}).get("SEETHIS_CHROME_PROFILE", "")
        # a carried profile keeps A's path when B has nothing there, else goes to .../chrome/carried-*;
        # Chromes started by `seethis chrome` use .../chrome/s-*
        if prof and "/seethis/chrome/s-" not in prof and session.alive(m.get("pid")) and (not best or m["started"] > best["started"]):
            best = m
    if best:
        return {"kind": "session", "sid": best["id"], "netns": best["netns"]}
    for b in chrome.find_browsers():
        if ("/carried-" in b["udd"] or "bch-carryA-" in b["udd"]) and b["port"]:
            return {"kind": "desktop", "port": b["port"], "pid": b["pid"]}
    return None


def snap():
    f = find()
    if not f:
        print(json.dumps({"error": "no carried Chrome here"})); return
    who = "fetch('/whoami').then(r=>r.text())"
    if f["kind"] == "session":
        nsp = f"/run/netns/{f['netns']}"
        s = chrome._in_netns(nsp, "snapshot", {})
        form = [t for t in s["tabs"] if t["url"].endswith("/form")]
        s["server_login"] = chrome._in_netns(nsp, "eval", {"tid": form[0]["id"], "expr": who})["value"] if form else None
    else:
        s = chrome.capture_all(f["port"])
        form = [t for t in s["tabs"] if t["url"].endswith("/form")]
        s["server_login"] = cdp.evaluate(f["port"], form[0]["id"], who) if form else None
    s["found"] = f
    print(json.dumps(s))


def clean():
    st = load()
    f = None
    try:
        f = find()
    except Exception:  # noqa: BLE001
        pass
    if f and f["kind"] == "session":
        from seethis import session
        session.stop(f["sid"])
    elif f:
        st["procs"].append(f["pid"])
    for p in st["procs"]:
        try:
            os.kill(p, 9)
        except OSError:
            pass
    for r in st["roots"]:
        shutil.rmtree(r, ignore_errors=True)
    for d in os.listdir(chrome.STATE_ROOT) if os.path.isdir(chrome.STATE_ROOT) else []:
        if d.startswith("carried-"):
            shutil.rmtree(os.path.join(chrome.STATE_ROOT, d), ignore_errors=True)
    try:
        os.unlink(STATE)
    except OSError:
        pass
    print("clean")


if __name__ == "__main__":
    cmd = sys.argv[1]
    {"start": lambda: start(sys.argv[2]), "find": lambda: print(json.dumps(find())), "snap": snap, "clean": clean}[cmd]()
