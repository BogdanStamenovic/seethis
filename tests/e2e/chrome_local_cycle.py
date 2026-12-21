"""One local freeze/restore cycle of a Chrome session, through the session provider's hooks, with criu run
the way the beam mover runs it (same args). Same machine, so it proves the Chrome side (hooks, flags,
state checks), not the transport. Root (sudo). Usage:
  sudo -E PYTHONPATH=src python3 tests/e2e/chrome_local_cycle.py SESSION_ID [IMGDIR]
Prints one JSON line: before/after per tab, verdicts, timings."""
import json, os, shutil, subprocess, sys, time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))
from seethis import session  # noqa: E402
from seethis.adapters import chrome  # noqa: E402

PROBE = ('[(document.querySelector("video")||{}).currentTime ?? null, (document.querySelector("video")||{}).paused ?? null,'
         ' window.__live || null, localStorage.getItem("tok"), sessionStorage.getItem("st")]')


def probe(netns_path):
    out = {}
    pages = chrome._in_netns(netns_path, "pages", {})["pages"]
    for p in pages:
        if p["url"].startswith("http"):
            try:
                out[p["url"]] = chrome._in_netns(netns_path, "eval", {"tid": p["id"], "expr": PROBE}, timeout=40)["value"]
            except Exception as e:  # noqa: BLE001
                out[p["url"]] = f"ERR {str(e)[-120:]}"
    return out


def main():
    sid = sys.argv[1]
    img = sys.argv[2] if len(sys.argv) > 2 else f"/dev/shm/bch-cycle-{sid}"
    rec = session.find(sid)
    prov = session.SessionProvider()
    t = session._target(rec)
    nsp = t.meta["netns_path"]
    X = '[window.__live || null]'
    full_a = chrome._in_netns(nsp, "full", {"extra": X})
    res = {"before": probe(nsp)}
    t0 = time.time()
    prov.pre_dump(t)
    res["pre_dump_s"] = round(time.time() - t0, 3)
    res["captured_tabs"] = len(t.meta.get("chrome_state", {}).get("tabs", []))
    shutil.rmtree(img, ignore_errors=True)
    os.makedirs(img)
    t1 = time.time()
    r = subprocess.run(["nsenter", f"--net={nsp}", "criu", "dump", "-t", str(t.root_pid), "-D", img,
                        "--leave-stopped", "--network-lock", "skip", "--skip-in-flight", *t.criu_dump_args,
                        "-o", "dump.log"], capture_output=True, text=True)
    res["dump_s"] = round(time.time() - t1, 3)
    if r.returncode:
        res["dump_error"] = subprocess.run(["grep", "Error", f"{img}/dump.log"], capture_output=True, text=True).stdout[-800:]
        subprocess.run(["kill", "-CONT", *map(str, session.tree_pids(t.root_pid))])
        print(json.dumps(res)); return 1
    res["image_mb"] = int(subprocess.run(["du", "-sm", img], capture_output=True, text=True).stdout.split()[0])
    # what core does with the plan's "dirs": unix-socket bind dirs must exist on B (Chrome's SingletonSocket dir)
    prof = (t.meta.get("env") or {}).get("SEETHIS_CHROME_PROFILE", "")
    sock = os.readlink(os.path.join(prof, "SingletonSocket")) if os.path.islink(os.path.join(prof, "SingletonSocket")) else None
    rd_copy = img + ".rundir"
    shutil.rmtree(rd_copy, ignore_errors=True)
    subprocess.run(["cp", "-a", rec["run_dir"], rd_copy])  # core ships open/mapped files; this stands in for that
    pids = session.tree_pids(t.root_pid)
    subprocess.run(["kill", "-9", *map(str, pids)])
    time.sleep(0.5)
    t2 = time.time()
    extra = prov.prepare_restore(t.meta)
    subprocess.run(["cp", "-a", "-n", rd_copy + "/.", rec["run_dir"] + "/"])
    shutil.rmtree(rd_copy, ignore_errors=True)
    if sock:
        os.makedirs(os.path.dirname(sock), exist_ok=True)
        os.chown(os.path.dirname(sock), rec["uid"], rec["gid"])
    r = subprocess.run(["nsenter", f"--net={extra['netns']}", "criu", "restore", "-d", "-D", img,
                        *t.criu_restore_args, "-o", "restore.log"], capture_output=True, text=True)
    res["restore_s"] = round(time.time() - t2, 3)
    if r.returncode:
        res["restore_error"] = subprocess.run(["grep", "Error", f"{img}/restore.log"], capture_output=True, text=True).stdout[-800:]
        print(json.dumps(res)); return 1
    t3 = time.time()
    try:
        res["verify"] = chrome.session_verify(t.meta, t.root_pid)
        session.priv_restored(t.meta, t.root_pid)
    except Exception as e:  # noqa: BLE001
        res["verify_error"] = str(e)
    res["verify_s"] = round(time.time() - t3, 3)
    time.sleep(2)
    nsb = f"/run/netns/{t.meta['netns']}"
    full_b = chrome._in_netns(nsb, "full", {"extra": X})
    time.sleep(2)
    full_c = chrome._in_netns(nsb, "full", {"extra": X})
    res["after"] = probe(nsb)
    sys.path.insert(0, os.path.dirname(__file__))
    import chrome_check
    res["check"] = chrome_check.main(full_a, full_b, full_c)
    shutil.rmtree(img, ignore_errors=True)
    print(json.dumps(res))
    return 0


sys.exit(main())
