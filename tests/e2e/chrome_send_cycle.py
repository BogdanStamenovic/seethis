#!/usr/bin/env python3
"""Send-style freeze/restore cycles of a Chrome session on ONE host, through the same code a move runs:
A: SessionProvider.pre_dump -> proc.inspect -> rootops dump (mover.freeze_and_ship's spec) -> kill A's tree
B: prepare_restore -> rootops restore in a fresh pid ns, in its own scope (mover.restore_here's spec)
   -> post_restore -> verify_restore (Chrome's verify + repair).
Not covered: the transport and file staging (same host, files are already in place).
`seethis send` refuses a same-host B (the session id is taken), hence this harness.

usage (as the user; uses sudo -n through rootops): chrome_send_cycle.py SESSION_ID [N]
Each cycle prints one JSON line: timings, verify result, chrome_check verdict per tab. Images are deleted.
"""
import json, os, shutil, signal, subprocess, sys, time, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
sys.path.insert(0, HERE)
os.environ.setdefault("SEETHIS_NO_VIEWER", "1")
from seethis import session  # noqa: E402
from seethis.adapters import chrome  # noqa: E402
from seethis.beam import mover, proc  # noqa: E402
import chrome_check  # noqa: E402

X = "[window.__live || null]"


def full(nsp):
    return chrome._in_netns(nsp, "full", {"extra": X}, timeout=120)


PROBES = ["1+1", "history.length", "sessionStorage.length", "document.cookie.length", "localStorage.length",
          "document.activeElement && document.activeElement.id", "document.querySelectorAll('input,select,textarea').length"]


def probe(nsp):
    """Each tab, each sync-IPC-ish expression on its own, short timeouts: which one kills a tab."""
    out = {}
    for p in chrome._in_netns(nsp, "pages", {})["pages"]:
        if not p["url"].startswith("http"):
            continue
        row = []
        for e in PROBES:
            t = time.time()
            try:
                v = chrome._in_netns(nsp, "eval1", {"tid": p["id"], "expr": e}, timeout=12)["value"]
            except Exception as ex:  # noqa: BLE001
                v = "ERR " + str(ex)[-60:]
            row.append([e[:24], v, round(time.time() - t, 2)])
            if str(v).startswith("ERR"):
                break
        out[p["url"].split("/", 3)[-1]] = row
    return out


def cycle(sid: str) -> dict:
    res = {"sid": sid}
    rec = session.find(sid)
    t = session._target(rec)
    prov = session.SessionProvider()
    nsp = t.meta["netns_path"]
    full_a = full(nsp)
    t0 = time.time()
    prov.pre_dump(t)
    res["pre_dump_s"] = round(time.time() - t0, 3)
    info = proc.inspect(t.root_pid, t.meta.get("pids"), own_netns=True)
    if info.blockers:
        res["error"] = "blockers: " + "; ".join(info.blockers)
        return res
    mid = uuid.uuid4().hex[:8]
    wd = mover.workdir("bch-cyc", mid)
    img = os.path.join(wd, "img")
    try:
        d = mover.rootop("dump", {"pid": t.root_pid, "img": img, "uid": os.getuid(), "args": list(t.criu_dump_args),
                                  "netns": nsp, "mntns": f"/proc/{t.root_pid}/ns/mnt" if info.fsroot else None,
                                  "pidns": f"/proc/{t.root_pid}/ns/pid" if info.pidns else None,
                                  "ns_root": proc.ns_pid(t.root_pid) if info.pidns else None}, wd)
        res["dump_s"] = d.get("dump_s")
        if not d.get("ok"):
            res["error"] = "dump: " + str(d.get("error"))[-600:]
            return res
        res["image_mb"] = int(subprocess.run(["du", "-sm", img], capture_output=True, text=True).stdout.split()[0])
        # A retires its copy (finish_on_a), and its helper with it: here B is the same host
        old = session.read_meta(sid) or {}
        for p in reversed(info.pids):
            try:
                os.kill(p, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if info.tcp:
            mover.rootop_unlock(t.root_pid)
        for _ in range(200):
            if not any(os.path.exists(f"/proc/{p}") for p in info.pids):
                break
            time.sleep(0.02)
        if old.get("helper_pid"):
            subprocess.run(["sudo", "-n", "kill", "-9", str(old["helper_pid"])], capture_output=True)
        time.sleep(0.3)
        t1 = time.time()
        meta = json.loads(json.dumps(t.meta))
        extra = prov.prepare_restore(meta) or {}
        cdirs = [x.rstrip("/") for x in meta.get("carry_dirs", [])]
        dirs = sorted(info.cwds | {os.path.dirname(p) for p in info.unix_binds} | {os.path.dirname(x) for x in cdirs})
        spec = {"img": img, "stage": wd, "files": [], "args": list(t.criu_restore_args) + list(extra.get("restore_args", [])),
                "env": extra.get("env", {}), "netns": extra.get("netns"), "binds": extra.get("binds", []),
                "hide": extra.get("hide", []), "ovl": f"/dev/shm/seethis-ovl-bch-{mid}", "adopt_tty": None,
                "pidns": True, "mkdirs": dirs, "uid": os.getuid(), "gid": os.getgid(), "devpts": info.has_pty,
                "unit": f"seethis-session-bch-{mid}"}
        r = mover.rootop("restore", spec, wd, scope=spec["unit"])
        res["restore_s"] = round(time.time() - t1, 3)
        if not r.get("ok"):
            res["error"] = "restore: " + str(r.get("error"))[-600:]
            return res
        t2 = time.time()
        try:
            prov.post_restore(meta, r["pid"])
            res["verify"] = chrome.session_verify(meta, r["pid"])
        except Exception as e:  # noqa: BLE001
            res["error"] = f"verify: {type(e).__name__}: {e}"[:600]
            return res
        res["verify_s"] = round(time.time() - t2, 3)
        print(json.dumps({"progress": "verified", "verify": res["verify"], "restore_s": res["restore_s"]}), flush=True)
        res["probe"] = probe(f"/run/netns/{meta['netns']}")
        print(json.dumps({"progress": "probed", "probe": res["probe"]}), flush=True)
        time.sleep(2)
        nsb = f"/run/netns/{meta['netns']}"
        b = full(nsb)
        time.sleep(2)
        c = full(nsb)
        v = chrome_check.main(full_a, b, c)
        res["pass"] = v.get("pass")
        res["tabs"] = {u.split("/", 3)[-1][:24]: {k: x for k, x in tv.items() if x is not True} for u, tv in v.get("tabs", {}).items()}
        return res
    finally:
        subprocess.run(["sudo", "-n", "rm", "-rf", wd], capture_output=True)


def main():
    sid = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    for i in range(n):
        try:
            r = cycle(sid)
        except Exception as e:  # noqa: BLE001
            r = {"error": f"harness: {type(e).__name__}: {e}"[:600]}
        r["i"] = i + 1
        print(json.dumps(r), flush=True)
        if r.get("error") and not session.alive((session.read_meta(sid) or {}).get("pid")):
            break
        time.sleep(3)


if __name__ == "__main__":
    main()
