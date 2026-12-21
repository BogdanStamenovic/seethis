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


def free_display(lo=DISP, hi=DISP + 40):
    """A display number with no live X server. Xvnc refuses one whose /tmp/.X<N>-lock exists, and our
    cleanup SIGKILLs Xvnc, which leaves the lock: drop locks whose owner is dead (and only those)."""
    for d in range(lo, hi):
        lock = f"/tmp/.X{d}-lock"
        try:
            owner = int(open(lock).read().strip())
        except (OSError, ValueError):
            if not os.path.exists(f"/tmp/.X11-unix/X{d}"):
                return d
            continue
        if not os.path.exists(f"/proc/{owner}"):
            for f in (lock, f"/tmp/.X11-unix/X{d}"):
                try:
                    os.unlink(f)
                except OSError:
                    pass
            return d
    raise SystemExit(f"chrome_carry_ctl: no free X display in :{lo}-:{hi - 1}")


def start(site):
    st = load()
    disp = free_display()
    root = f"/dev/shm/bch-carryA-{os.getpid()}"
    os.makedirs(root)
    st["roots"].append(root)
    env, kp = keyring_up(root)
    st["procs"] += kp
    # -nolisten unix as session.py: only the abstract socket, so no /tmp/.X11-unix is needed (batch 10/13: in
    # the guest this Xvnc never came up and Chrome said "Missing X server or $DISPLAY")
    xlog = os.path.join(root, "xvnc.log")
    # batch 16: in the guest this Xvnc segfaulted at start (signal 11) while a session's Xvnc ran fine: start it
    # exactly as session.py's start_x does, with the session's software-GL environment (Mesa llvmpipe)
    from seethis import session as _s
    xenv = dict(env, USER=os.environ.get("USER", "bodas"), LOGNAME=os.environ.get("USER", "bodas"),
                LANG=os.environ.get("LANG", "C.UTF-8"), **_s.SOFT_GL_ENV)
    x = subprocess.Popen(["Xvnc", f":{disp}", "-geometry", "1280x800", "-depth", "24", "-SecurityTypes", "None",
                          "-rfbport", "-1", "-rfbunixpath", os.path.join(root, "vnc"), "-rfbunixmode", "0600",
                          "-AlwaysShared", "-nolisten", "tcp", "-nolisten", "unix", "-rendernode", "/nonexistent",
                          "-desktop", "bch-carry"],
                         stdout=open(xlog, "w"), stderr=subprocess.STDOUT, env=xenv, cwd=env["HOME"], start_new_session=True)
    st["procs"].append(x.pid)
    save(st)
    for _ in range(100):  # up when it accepts on its abstract socket
        if x.poll() is not None:
            break
        if f"@/tmp/.X11-unix/X{disp}" in open("/proc/net/unix").read():
            break
        time.sleep(0.1)
    else:
        x.poll()
    time.sleep(1)  # still there a second later? (one that dies after binding passed the wait in batch 15)
    x.poll()
    if x.returncode is not None or f"@/tmp/.X11-unix/X{disp}" not in open("/proc/net/unix").read():
        lines = open(xlog, errors="replace").read().strip().splitlines()
        # Xvnc's backtrace lines ("(EE) 3: /usr/lib/...so (fn+0x..)") name the crashing module: keep those
        bt = [l.replace("(EE) ", "") for l in lines if l.startswith("(EE)") and len(l.strip()) > 5][:8]
        tail = bt or lines[-4:]
        raise AssertionError(f"Xvnc :{disp} did not come up ({'exited ' + str(x.returncode) if x.returncode is not None else 'no socket in 10 s'}): "
                             + " / ".join(l[:110] for l in tail))
    prof = os.path.join(root, "profile")
    ch = subprocess.Popen([chrome.chrome_binary(), f"--user-data-dir={prof}", "--password-store=gnome-libsecret",
                           "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={PORT_A}",
                           "--ozone-platform=x11", "--autoplay-policy=no-user-gesture-required", site + "/video"],
                          stdout=open(os.path.join(root, "chromeA.log"), "w"), stderr=subprocess.STDOUT,
                          env=dict(env, DISPLAY=f":{disp}"), start_new_session=True)
    st["procs"].append(ch.pid)
    save(st)
    P = PORT_A
    if not cdp.wait_up(P, 60):  # 60: a cold start in the 2.4 GB VM is slow
        try:
            lines = open(os.path.join(root, "chromeA.log"), errors="replace").read().strip().splitlines()
        except OSError:
            lines = []
        # the runner keeps ~500 chars: Chrome's ERROR/FATAL lines first, without their [pid:tid:time:LEVEL:file] prefix
        bad = [l.split("] ", 1)[-1] for l in lines if any(k in l for k in (":ERROR:", ":FATAL:", "Missing", "cannot", "Failed"))]
        tail = (bad or lines)[-4:]
        alive = ch.poll() is None
        # batch 15: Xvnc's socket had appeared, yet Chrome said "Missing X server": say whether Xvnc is still
        # alive and what it logged (an Xvnc that starts and then exits looks up to the wait above)
        xs = "Xvnc alive" if x.poll() is None else f"Xvnc EXITED {x.returncode}"
        xl = [l[:160] for l in open(xlog, errors="replace").read().strip().splitlines()[-3:]]
        tail = [xs + ": " + " / ".join(xl)] + tail
        raise AssertionError(f"chrome A did not open DevTools in 60 s ({'still running' if alive else f'exited {ch.returncode}'});"
                             f" its log: {' / '.join(x[:200] for x in tail) or '(empty)'}")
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
    # TERM first: Xvnc removes its /tmp/.X<N>-lock only on a clean exit (a KILL left it behind and the next
    # start on that display failed, seen in the VM batch), then KILL whatever is left
    for sig in (15, 9):
        for p in st["procs"]:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        if sig == 15:
            for _ in range(20):
                if not any(os.path.exists(f"/proc/{p}") for p in st["procs"]):
                    break
                time.sleep(0.1)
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


def preflight():
    """What start needs on this host, said plainly instead of as a traceback."""
    miss = [t for t in ("Xvnc", "dbus-daemon", "gnome-keyring-daemon", "secret-tool") if not shutil.which(t)]
    if miss:
        raise SystemExit(f"chrome_carry_ctl: missing on {os.uname().nodename}: {', '.join(miss)}")
    import socket
    s = socket.socket()
    try:
        if s.connect_ex(("127.0.0.1", PORT_A)) == 0:
            raise SystemExit(f"chrome_carry_ctl: port {PORT_A} is taken on {os.uname().nodename}")
    finally:
        s.close()


if __name__ == "__main__":
    cmd = sys.argv[1]
    try:
        if cmd == "start":
            preflight()
        {"start": lambda: start(sys.argv[2]), "find": lambda: print(json.dumps(find())), "snap": snap, "clean": clean}[cmd]()
    except SystemExit:
        raise
    except Exception as e:  # one line the runner's table keeps whole: the error first, then where
        import traceback
        tb = traceback.extract_tb(e.__traceback__)[-3:]
        print(f"chrome_carry_ctl {cmd} on {os.uname().nodename}: {type(e).__name__}: {e} @ "
              + " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno}" for f in reversed(tb)), file=sys.stderr)
        sys.exit(1)
