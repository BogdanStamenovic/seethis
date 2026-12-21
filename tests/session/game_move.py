"""aliens A -> B -> A through `seethis send`, with input_probe.py on whichever machine has it: focus, key events
delivered to the focused window (XTest and RFB), and whether the player moves. For the report that input
stops working after a cross-machine move (games suite, batch 1221-0503 job 7), which a local cycle does
not reproduce.

Run on A as the user; B must have this checkout at the same path (seethis-vm does) and passwordless sudo.
Usage: python3 tests/session/game_move.py B_HOST A_NAME
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
B, ANAME = sys.argv[1:3]
GCTL = "/home/bodas/data/seethis-wt/games/tests/e2e/games/gctl.py"
ENV = dict(os.environ, SEETHIS_BIN=f"{ROOT}/bin/seethis", SEETHIS_NS_PREFIX="bs")


def on(host, cmd):
    r = subprocess.run(["ssh", host, cmd] if host else ["bash", "-c", cmd], capture_output=True, text=True, env=ENV)
    return r.stdout, r.stderr


def probe(host, sid):
    out, err = on(host, f"sudo -n python3 {ROOT}/tests/session/input_probe.py {sid} {GCTL}")
    try:
        r = json.loads(out)
    except ValueError:
        return {"error": (out + err)[-600:]}
    return {"host": r["host"], "server": r["state"].get("server"), "focus": r["state"].get("focus"),
            "tops": [(t["id"], t["class"], t["geom"]) for t in r["state"].get("tops", [])],
            "xtest": r["xtest"], "rfb": r["rfb"], "log": r.get("session_log_tail", "")[-400:]}


def gctl_drive(host, sid):
    """The games suite's own path: gctl drive -> `seethis exec` -> gx.py XTest. Timed, because gctl waits for
    the helper pid that `seethis exec` returns to exit; a wrong pid made every drive take its 10 s timeout."""
    def x():
        out, _ = on(host, f"cd /tmp && python3 {GCTL} state aliens {sid}")
        try:
            return json.loads(out.strip().splitlines()[-1]).get("player_x")
        except (ValueError, IndexError):
            return None
    x0 = x(); t0 = time.time()
    on(host, f"cd /tmp && python3 {GCTL} drive aliens {sid} right")
    return {"player_x": [x0, x()], "drive_s": round(time.time() - t0, 2)}


def send(src, dst, sid):
    out, err = on(src, f"cd {ROOT} && SEETHIS_REMOTE={ROOT}/bin/seethis bin/seethis send {dst} --pick session:{sid} "
                       f"--yes --json --no-view")
    try:
        return json.loads(out)
    except ValueError:
        return {"ok": False, "error": (out + err)[-600:]}


out, _ = on("", f"cd /tmp && python3 {GCTL} start aliens")
sid = json.loads(out.strip().splitlines()[-1])["sid"]
on("", f"python3 {GCTL} drive aliens {sid} play")
res = {"sid": sid, "A": probe("", sid)}
res["A"]["gctl"] = gctl_drive("", sid)
o = send("", B, sid)
res["send_a2b"] = {k: o.get(k) for k in ("ok", "freeze_to_running_s", "error")}
if o.get("ok"):
    time.sleep(2)
    res["B"] = probe(B, sid)
    res["B"]["gctl"] = gctl_drive(B, sid)
    o2 = send(B, ANAME, sid)
    res["send_b2a"] = {k: o2.get(k) for k in ("ok", "freeze_to_running_s", "error")}
    if o2.get("ok"):
        time.sleep(2)
        res["A_again"] = probe("", sid)
        res["A_again"]["gctl"] = gctl_drive("", sid)
print(json.dumps(res, indent=1))
for host in ("", B):
    on(host, f"python3 {GCTL} stop {sid}")


def moved(p, k):
    x = (p.get(k) or {}).get("player_x") or [None, None]
    return None not in x and x[1] != x[0]


summary = {where: {k: moved(res.get(where, {}), k) for k in ("xtest", "rfb", "gctl")} for where in ("A", "B", "A_again")}
for where in ("A", "B", "A_again"):
    d = (res.get(where, {}).get("gctl") or {}).get("drive_s")
    summary[where]["gctl_under_3s"] = d is not None and d < 3
    print(f"{where}: gctl drive took {d} s")
print("input moves the player:", json.dumps(summary))
ok = all(v for s in summary.values() for v in s.values())
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
