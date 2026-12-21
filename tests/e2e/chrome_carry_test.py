#!/usr/bin/env python3
"""chrome-carry end to end on one machine (A and B in one process pair, an in-memory channel between them).

A: a NORMAL Chrome (sandbox on, GPU allowed, own Xvnc display standing in for a desktop) on a TEST profile,
   with a TEST keyring: a private D-Bus session bus + gnome-keyring-daemon in a temp HOME, so Chrome stores
   its "Chrome Safe Storage" secret there and encrypts cookies as v11. Bogdan's keyring and profile are
   never touched. Tabs: playing video (front), login + history, half-filled form.
B: SEETHIS_CARRY_TARGET=session (or desktop): receive() puts the profile in place, converts or re-encrypts
   the cookie key, starts Chrome with --restore-last-session and re-applies page state over DevTools.
Checks by program: v11 cookies on A, server-side login seen from B's Chrome, per-tab URLs, form fields,
scroll, media time >= captured and advancing, and timings/bytes. Prints one JSON report.

usage: chrome_carry_test.py [--target session|desktop] [--keep]
"""
import argparse, io, json, os, queue, shutil, sqlite3, subprocess, sys, tarfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
from seethis.adapters import cdp, chrome  # noqa: E402

SITE = os.environ.get("E2E_CHROME_SITE", "http://192.168.1.139:47301")
PORT_A = 47331
DISP = 473


class Pipe:
    """Two connected in-memory Channels; send_dir measures what the wire would carry (tar + zstd -3)."""
    def __init__(self):
        self.q = {"ab": queue.Queue(), "ba": queue.Queue()}
        self.bytes = 0

    def end(self, me):
        pipe, out, inn = self, ("ab" if me == "a" else "ba"), ("ba" if me == "a" else "ab")

        class End:
            def send_json(self, obj):
                pipe.q[out].put(("json", json.dumps(obj)))

            def recv_json(self):
                k, v = pipe.q[inn].get(timeout=300)
                assert k == "json", k
                return json.loads(v)

            def send_dir(self, entries):  # same shape as core's Link.send_dir
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as t:
                    for src, arc in entries:
                        t.add(src, arcname=arc)
                from compression import zstd
                z = zstd.compress(buf.getvalue(), level=3)
                pipe.bytes += len(z)
                pipe.q[out].put(("dir", z))
                return {"raw": len(buf.getvalue()), "wire": len(z)}

            def recv_dir(self, path):
                k, z = pipe.q[inn].get(timeout=300)
                assert k == "dir", k
                from compression import zstd
                with tarfile.open(fileobj=io.BytesIO(zstd.decompress(z))) as t:
                    t.extractall(path, filter="fully_trusted")
                return {"wire": len(z)}
        return End()


def keyring_up(root, name="home"):
    home = os.path.join(root, name)
    os.makedirs(home, exist_ok=True)
    env = {"HOME": home, "XDG_DATA_HOME": os.path.join(home, ".local/share"), "XDG_RUNTIME_DIR": os.path.join(root, "xdg"),
           "PATH": "/usr/bin:/bin"}
    os.makedirs(env["XDG_RUNTIME_DIR"], mode=0o700, exist_ok=True)
    r = subprocess.run(["dbus-daemon", "--session", "--fork", "--print-address=1", "--print-pid=1"],
                       capture_output=True, text=True, env=env, check=True)
    addr, pid = r.stdout.split()[:2]
    env["DBUS_SESSION_BUS_ADDRESS"] = addr
    k = subprocess.Popen(["gnome-keyring-daemon", "--unlock", "--components=secrets", "--foreground"], stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, text=True)
    k.stdin.write("test\n"); k.stdin.close()
    time.sleep(1)
    return env, [int(pid), k.pid]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default="session")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    root = f"/dev/shm/bch-carry-{os.getpid()}"
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    rep = {"target": a.target}
    procs = []
    try:
        env, kpids = keyring_up(root)
        procs += kpids
        x = subprocess.Popen(["Xvnc", f":{DISP}", "-geometry", "1280x800", "-depth", "24", "-SecurityTypes", "None",
                              "-rfbport", "-1", "-rfbunixpath", os.path.join(root, "vnc"), "-nolisten", "tcp"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=env)
        procs.append(x.pid)
        time.sleep(1.5)
        prof = os.path.join(root, "profile")
        cenv = dict(env, DISPLAY=f":{DISP}")
        ch = subprocess.Popen([chrome.chrome_binary(), f"--user-data-dir={prof}", "--password-store=gnome-libsecret",
                               "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={PORT_A}",
                               "--ozone-platform=x11", "--autoplay-policy=no-user-gesture-required", SITE + "/video"],
                              stdout=open(os.path.join(root, "chromeA.log"), "w"), stderr=subprocess.STDOUT, env=cenv, start_new_session=True)
        procs.append(ch.pid)
        assert cdp.wait_up(PORT_A, 30), "chrome A did not come up"
        P = PORT_A
        first = cdp.pages(P)[0]["id"]
        t = cdp.open_tab(P, SITE + "/login?user=alice"); time.sleep(0.8)
        for n in (1, 2, 3):
            cdp.evaluate(P, t, f"location.href='{SITE}/page/{n}'; 1"); time.sleep(0.6)
        cdp.evaluate(P, t, "history.back(); 1"); time.sleep(0.6)
        cdp.evaluate(P, t, "window.scrollTo(0, 800); 1")
        f = cdp.open_tab(P, SITE + "/form"); time.sleep(0.8)
        cdp.evaluate(P, f, """document.getElementById('name').value='Ana Petrović'; document.getElementById('email').value='ana@example.org';
          document.getElementById('notes').value='carried\\nline two'; document.getElementById('size').value='XL';
          document.getElementById('terms').checked=true; document.getElementById('pay_card').checked=true;
          document.getElementById('rich').innerHTML='<i>rich</i> text'; window.scrollTo(0, 300);
          const n=document.getElementById('name'); n.focus({preventScroll:true}); n.setSelectionRange(2,6); 1""")
        b = cdp.browser(P); b.call("Target.activateTarget", targetId=first); b.close()
        time.sleep(6)
        before = chrome.capture_all(P)
        rep["secret_in_test_keyring"] = chrome.keyring_secret(env["DBUS_SESSION_BUS_ADDRESS"]) is not None
        prov = chrome.ChromeCarryProvider()
        tg = [x for x in prov.discover() if x.root_pid == ch.pid]
        assert tg, "provider did not find the test Chrome"
        tg = tg[0]
        rep["discover"] = {"id": tg.id, "detail": tg.detail, "port": tg.meta["port"], "store": tg.meta["store"]}
        pipe = Pipe()
        os.environ["SEETHIS_CARRY_TARGET"] = a.target
        if a.target == "desktop":
            # B: its own test keyring that already holds a DIFFERENT Chrome secret, and its own display
            envb, kb = keyring_up(root, "homeB")
            procs += kb
            chrome.keyring_store(os.urandom(12).hex().encode(), envb["DBUS_SESSION_BUS_ADDRESS"])
            xb = subprocess.Popen(["Xvnc", f":{DISP + 1}", "-geometry", "1280x800", "-depth", "24", "-SecurityTypes", "None",
                                   "-rfbport", "-1", "-rfbunixpath", os.path.join(root, "vncB"), "-nolisten", "tcp"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(xb.pid)
            time.sleep(1.5)
            os.environ.update(SEETHIS_CARRY_DBUS=envb["DBUS_SESSION_BUS_ADDRESS"], DISPLAY=f":{DISP + 1}")
            os.environ.pop("WAYLAND_DISPLAY", None)
        out = {}

        def recv():
            try:
                prov.receive({}, pipe.end("b"))
                out["b"] = "ok"
            except Exception as e:  # noqa: BLE001
                out["b"] = f"{type(e).__name__}: {e}"
        th = threading.Thread(target=recv)
        th.start()
        t0 = time.time()
        try:
            prov.send(tg, pipe.end("a"))
            out["a"] = "ok"
        except Exception as e:  # noqa: BLE001
            out["a"] = f"{type(e).__name__}: {e}"
        th.join(300)
        rep["wall_s"] = round(time.time() - t0, 2)
        rep["a"], rep["b"] = out.get("a"), out.get("b")
        res = getattr(prov, "last", None) or {}
        if res.get("pid"):
            procs.append(res["pid"])
        rep["result"] = {k: res.get(k) for k in ("key", "stats", "udd", "session", "applied")}
        rep["wire_bytes"] = pipe.bytes
        # v11 on A's copy? check the carried profile on B (same bytes as A's, before conversion: we look at the result)
        udd = res.get("udd")
        if udd:
            db = sqlite3.connect(os.path.join(udd, "Default", "Cookies"))
            rep["b_cookie_prefixes"] = sorted({bytes(v[:3]).decode() for (v,) in db.execute("select encrypted_value from cookies") if v})
            db.close()
        # after: snapshot B
        if res.get("session"):
            from seethis import session
            nsp = f"/run/netns/{session.find(res['session'])['netns']}"
            snap = lambda: chrome._in_netns(nsp, "snapshot", {})
            who = lambda tid: chrome._in_netns(nsp, "eval", {"tid": tid, "expr": "fetch('/whoami').then(r=>r.text())"})["value"]
        else:
            snap = lambda: chrome.capture_all(res["port"])
            who = lambda tid: cdp.evaluate(res["port"], tid, "fetch('/whoami').then(r=>r.text())")
        s1 = snap(); time.sleep(2); s2 = snap()
        tabs = {}
        for tb in before["tabs"]:
            if not tb["url"].startswith("http"):
                continue
            m1 = next((x for x in s1["tabs"] if x["url"] == tb["url"]), None)
            m2 = next((x for x in s2["tabs"] if x["url"] == tb["url"]), None)
            r = {"present": bool(m1)}
            if m1:
                pa, pb = tb.get("page") or {}, m1.get("page") or {}
                r["fields"] = pa.get("fields") == pb.get("fields")
                r["scroll"] = pa.get("scroll") == pb.get("scroll")
                r["focus"] = pa.get("focus") == pb.get("focus")
                r["history"] = (tb.get("history") or {}).get("urls") == (m1.get("history") or {}).get("urls")
                ma, mb, mc = pa.get("media", []), pb.get("media", []), ((m2 or {}).get("page") or {}).get("media", [])
                r["media"] = [{"before": round(x["t"], 2), "after": round(y["t"], 2), "later": round(z["t"], 2),
                               "playing": not y["paused"], "ok": y["t"] >= x["t"] - 0.5 and z["t"] > y["t"] and not y["paused"]}
                              for x, y, z in zip(ma, mb, mc)]
                if "/form" in tb["url"]:
                    r["server_login"] = who(m1["id"])
            tabs[tb["url"]] = r
        rep["tabs"] = tabs
        rep["pass"] = (rep["a"] == "ok" and rep["b"] == "ok" and all(
            v["present"] and v["fields"] and v["scroll"] and all(m["ok"] for m in v["media"]) for v in tabs.values())
            and any(v.get("server_login") == "alice" for v in tabs.values()))
    finally:
        if not a.keep:
            for p in procs:
                try:
                    os.kill(p, 9)
                except OSError:
                    pass
            res = rep.get("result") or {}
            if res.get("session"):
                from seethis import session
                try:
                    session.stop(res["session"])
                except Exception:  # noqa: BLE001
                    pass
            shutil.rmtree(root, ignore_errors=True)
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
