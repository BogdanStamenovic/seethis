#!/usr/bin/env python3
"""Host-side control of a test Chrome session, for the e2e runner (runs on either machine).
  chrome_ctl.py start SITE [YT_URL]     start `seethis chrome` with the test tabs; prints {"sid", "netns", ...}
  chrome_ctl.py snap SID                full DevTools snapshot (tabs, page state, history, storage, cookies)
  chrome_ctl.py stop SID
  chrome_ctl.py site                    make sure the test site runs here on port 47301 (archserver only)
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "src"))
from seethis import session  # noqa: E402
from seethis.adapters import chrome  # noqa: E402

X = '[window.__live || null]'


def netns(sid):
    return f"/run/netns/{session.find(sid)['netns']}"


def main(a):
    if a[0] == "site":
        import urllib.request
        try:
            urllib.request.urlopen("http://127.0.0.1:47301/whoami", timeout=3).read()
            print("up"); return
        except Exception:
            pass
        d = "/mnt/offload/bch" if os.path.isdir("/mnt/offload") else "/tmp/bch-site"
        os.makedirs(d, exist_ok=True)
        media = os.path.join(d, "bch-test.webm")
        if not os.path.exists(media):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=300",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=300", "-c:v", "libvpx-vp9", "-b:v", "300k",
                            "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus", "-b:a", "48k", media], check=True)
        subprocess.Popen(["setsid", "-f", "python3", os.path.join(HERE, "chrome_site.py"), "0.0.0.0", "47301",
                          os.path.join(d, "site.log"), media], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1); print("started"); return
    if a[0] == "start":
        # --jit=MODE (e2e: E2E_CHROME_JIT on the controller) -> SEETHIS_CHROME_JIT for this session's Chrome
        for x in [x for x in a if x.startswith("--jit=")]:
            os.environ["SEETHIS_CHROME_JIT"] = x.split("=", 1)[1]
            a.remove(x)
        site, yt = a[1], (a[2] if len(a) > 2 else "")
        m = chrome.start_session([site + "/video"], name="bch-e2e", extra=["--autoplay-policy=no-user-gesture-required"])
        nsp = f"/run/netns/{m['netns']}"
        cmd = ["nsenter", f"--net={nsp}", "setpriv", f"--reuid={os.getuid()}", f"--regid={os.getgid()}", "--init-groups",
               "env", f"PYTHONPATH={REPO}/src", "python3", os.path.join(HERE, "proto", "setup_tabs.py"), "9222", site, yt]
        r = subprocess.run(["sudo", "-n"] + cmd, capture_output=True, text=True, timeout=180)
        if r.returncode:
            raise SystemExit(f"setup_tabs failed: {r.stderr[-800:]}")
        print(json.dumps({"sid": m["id"], "netns": m["netns"], "token": json.loads(r.stdout.strip().splitlines()[0])["token"]}))
        return
    if a[0] == "settle":
        # Since the hook split (main d0b7854) B's tab check and any repair run AFTER `seethis send` returns, in a
        # detached child logging to ~/.local/state/seethis/late/<move id>.log. Wait for the newest such log
        # (one move at a time in the runner) to end with its result line, so the snapshot is not racing a repair.
        late = os.path.expanduser("~/.local/state/seethis/late")
        t0, out = time.time(), {"late": None}
        while time.time() - t0 < float(a[1] if len(a) > 1 else 50):
            logs = sorted((os.path.join(late, f) for f in (os.listdir(late) if os.path.isdir(late) else [])
                           if f.endswith(".log")), key=os.path.getmtime)
            logs = [f for f in logs if time.time() - os.path.getmtime(f) < 120]
            if logs:
                for line in reversed(open(logs[-1], errors="replace").read().splitlines()):
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if "ok" in r:
                        out = {"late": r, "log": logs[-1]}
                        break
                if out["late"]:
                    break
            time.sleep(1)
        out["waited_s"] = round(time.time() - t0, 1)
        print(json.dumps(out))
        return
    if a[0] == "snap":
        print(json.dumps(chrome._in_netns(netns(a[1]), "full", {"extra": X}, timeout=240)))
        return
    if a[0] == "stop":
        try:
            session.stop(a[1])
        except LookupError:
            pass
        return
    raise SystemExit(2)


main(sys.argv[1:])
