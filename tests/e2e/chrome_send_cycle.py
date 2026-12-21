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


FIELDS_LOOP = r"""
  const fields = [];
  for (const el of document.querySelectorAll('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) {
    const t = (el.type || '').toLowerCase();
    if (t === 'file' || t === 'hidden' || t === 'submit' || t === 'button' || t === 'reset' || t === 'image') continue;
    const f = {sel: PATH, tag: el.tagName.toLowerCase(), type: t};
    if (el.isContentEditable && el.tagName !== 'INPUT' && el.tagName !== 'TEXTAREA') { f.html = el.innerHTML; if (!f.html) continue; }
    else if (t === 'checkbox' || t === 'radio') { if (el.checked === el.defaultChecked) continue; f.checked = el.checked; }
    else if (el.tagName === 'SELECT') { const sel = [...el.options].map(o => o.selected); if (sel.every((s, i) => s === el.options[i].defaultSelected)) continue; f.selected = sel; }
    else { if (el.value === el.defaultValue) continue; f.value = el.value; }
    fields.push(f);
  }"""
PATHFN = r"""
  const path = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const parts = [];
    while (el && el.nodeType === 1 && el !== document.documentElement) {
      if (el.id) { parts.unshift('#' + CSS.escape(el.id)); break; }
      let i = 1, s = el;
      while ((s = s.previousElementSibling)) if (s.tagName === el.tagName) i++;
      parts.unshift(el.tagName.toLowerCase() + ':nth-of-type(' + i + ')');
      el = el.parentElement;
    }
    return parts.join(' > ');
  };"""
VARIANTS = [
    "(() => {" + FIELDS_LOOP.replace("PATH", "''") + " return fields.length; })()",
    "(() => {" + PATHFN + " return [...document.querySelectorAll('input, textarea, select')].map(path).length; })()",
    "(() => {" + PATHFN + FIELDS_LOOP.replace("PATH", "path(el)") + " return fields.length; })()",
    "(() => { const a = document.activeElement; return [a && a.id, a.selectionStart, a.selectionEnd, scrollX, scrollY, location.href, document.title]; })()",
    "(() => {" + PATHFN + FIELDS_LOOP.replace("PATH", "path(el)") + " const a = document.activeElement; return {fields, f: a && path(a), s: [scrollX, scrollY]}; })()",
]
BISECT = [
    "CSS.escape('name')",
    "document.querySelectorAll('input, textarea, select').length",
    "document.querySelectorAll('[contenteditable=\"\"], [contenteditable=\"true\"]').length",
    "[...document.querySelectorAll('input')].map(e => e.type + ':' + e.value).join('|')",
    "[...document.querySelectorAll('input')].map(e => e.defaultValue).join('|')",
    "[...document.querySelectorAll('input')].map(e => e.checked + '' + e.defaultChecked).join('|')",
    "document.getElementById('notes').value.length",
    "document.getElementById('notes').defaultValue.length",
    "[...document.querySelectorAll('select')].map(s => [...s.options].map(o => o.selected + '' + o.defaultSelected).join()).join('|')",
    "document.getElementById('rich') && document.getElementById('rich').isContentEditable",
    "document.getElementById('rich') && document.getElementById('rich').innerHTML.length",
    "[...document.querySelectorAll('input, textarea, select')].map(e => e.isContentEditable).join()",
    "document.getElementById('notes').selectionEnd",
    "[scrollX, scrollY]",
]
LAYOUT = ["scrollY", "document.getElementById('notes') ? document.getElementById('notes').selectionStart : -1",
          "document.body.offsetHeight", "document.title"]
PROBES = ["1+1", "history.length", "sessionStorage.length", "document.cookie.length", "localStorage.length",
          "document.activeElement && document.activeElement.id", "document.querySelectorAll('input,select,textarea').length"]


def timeline(nsp, secs):
    """'1+1' on each tab once a second, nothing else touching the pages: does a tab die by itself?"""
    pages = [p for p in chrome._in_netns(nsp, "pages", {})["pages"] if p["url"].startswith("http")]
    dead, t0 = {}, time.time()
    while time.time() - t0 < secs:
        for p in pages:
            k = p["url"].split("/", 3)[-1]
            if k in dead:
                continue
            try:
                chrome._in_netns(nsp, "eval1", {"tid": p["id"], "expr": "1+1"}, timeout=12)
            except Exception:  # noqa: BLE001
                dead[k] = round(time.time() - t0, 1)
        time.sleep(1)
    return {"secs": secs, "died_at": dead}


def steps(nsp):
    """The full snapshot's parts one by one, each followed by a liveness check of every tab."""
    from seethis.adapters import cdp
    pages = [p for p in chrome._in_netns(nsp, "pages", {})["pages"] if p["url"].startswith("http")]
    out = []
    parts = []
    for p in pages:
        k = p["url"].split("/", 3)[-1]
        parts += [(f"{k}:history", "history", {"tid": p["id"]}), (f"{k}:capture", "eval1", {"tid": p["id"], "expr": cdp.CAPTURE_JS}),
                  (f"{k}:storage", "eval1", {"tid": p["id"], "expr": "({ls: Object.assign({}, localStorage), ss: Object.assign({}, sessionStorage)})"}),
                  (f"{k}:extra", "eval1", {"tid": p["id"], "expr": X})]
    parts.append(("browser:cookies", "cookies", {}))
    if os.environ.get("CYC_BISECT"):
        if os.environ.get("CYC_BISECT") == "loop":
            g = [p for p in pages if p["url"].endswith("/page/2")][0]
            loops = ["(() => { let s = 0; for (let i = 0; i < 100; i++) s += i; return s; })()",
                     "(() => { let s = 0; for (let i = 0; i < 1e5; i++) s += i; return s; })()",
                     "(() => { let s = 0; for (let i = 0; i < 1e8; i++) s += i; return s; })()",
                     # wasm: a module exporting add(a, b); instantiating it compiles machine code (Liftoff)
                     "WebAssembly.instantiate(new Uint8Array([0,97,115,109,1,0,0,0,1,7,1,96,2,127,127,1,127,3,2,1,0,7,7,1,3,97,100,100,0,0,10,9,1,7,0,32,0,32,1,106,11])).then(r => r.instance.exports.add(40, 2))"]
            parts = [(f"page2:loop{i}", "eval1", {"tid": g["id"], "expr": e}) for i, e in enumerate(loops)] + parts
        f = [p for p in pages if p["url"].endswith("/form")][0]
        parts = parts if os.environ.get("CYC_BISECT") == "loop" else [(f"form:V{i}", "eval1", {"tid": f["id"], "expr": e}) for i, e in enumerate(VARIANTS)] + parts
    for name, op, arg in parts:
        t = time.time()
        try:
            chrome._in_netns(nsp, op, arg, timeout=12); r = "ok"
        except Exception as ex:  # noqa: BLE001
            r = "ERR " + str(ex)[-50:]
        alive = {}
        for p in pages:
            try:
                chrome._in_netns(nsp, "eval1", {"tid": p["id"], "expr": "1+1"}, timeout=12); alive[p["url"][-6:]] = 1
            except Exception:  # noqa: BLE001
                alive[p["url"][-6:]] = 0
        out.append([name, r, round(time.time() - t, 2), alive])
        print(json.dumps({"step": out[-1]}), flush=True)
        if 0 in alive.values():
            break
    return out


def probe(nsp, exprs=None):
    """Each tab, each sync-IPC-ish expression on its own, short timeouts: which one kills a tab."""
    out = {}
    for p in chrome._in_netns(nsp, "pages", {})["pages"]:
        if not p["url"].startswith("http"):
            continue
        row = []
        for e in exprs or PROBES:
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
                                  "ns_root": proc.ns_pid(t.root_pid) if info.pidns else None,
                                  "tree": list(info.pids)}, wd)  # as mover.freeze_and_ship: rootops records pkeys
        res["pkeys_dump"] = {k: v for k, v in d.items() if "pkey" in k}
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
        res["pkeys"] = {k: v for k, v in r.items() if "pkey" in k}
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
        # core since 3112c79: verify live, pause, answer A; A commits; B resumes and runs post_commit
        from seethis.beam import handover
        handover.pause(r["pid"])
        time.sleep(0.5)
        handover._signal(r["pid"], signal.SIGCONT)
        t3 = time.time()
        if hasattr(prov, "post_commit"):
            prov.post_commit(meta, r["pid"])
        res["post_commit_s"] = round(time.time() - t3, 2)
        # pid sweep check: chrome-carry must not offer the restored (pid-ns) Chrome, and every pid it reports
        # must be a Chrome browser process as seen from the host
        found = chrome.ChromeCarryProvider().discover()
        prof = (meta.get("env") or {}).get("SEETHIS_CHROME_PROFILE", "")
        res["carry_pids_ok"] = all("chrome" in " ".join(chrome._cmdline(t.root_pid))[:200] for t in found) and \
            not any(t.meta.get("udd") == prof for t in found)
        if os.environ.get("CYC_STOP_AFTER_VERIFY"):
            res["netns"] = meta["netns"]
            res["unit"] = spec["unit"]
            return res
        print(json.dumps({"progress": "verified", "verify": res["verify"], "restore_s": res["restore_s"]}), flush=True)
        nsb = f"/run/netns/{meta['netns']}"
        res["timeline"] = timeline(nsb, int(os.environ.get("CYC_IDLE", "30")))
        print(json.dumps({"progress": "idle-polled", "timeline": res["timeline"]}), flush=True)
        res["probe"] = probe(nsb, PROBES + LAYOUT)
        print(json.dumps({"progress": "probed", "probe": res["probe"]}), flush=True)
        res["steps"] = steps(nsb)
        print(json.dumps({"progress": "probed", "probe": res["probe"]}), flush=True)
        time.sleep(2)
        nsb = f"/run/netns/{meta['netns']}"
        b = full(nsb)
        time.sleep(2)
        c = full(nsb)
        v = chrome_check.main(full_a, b, c)
        res["pass"] = v.get("pass") and res["carry_pids_ok"]
        res["cookies"] = v.get("cookies")
        if not v.get("cookies"):
            ck = lambda x: {(c["name"], c["domain"]): c["value"][:24] for c in x["cookies"]}
            ca, cb = ck(full_a), ck(b)
            res["cookie_diff"] = {"lost": sorted(map(str, set(ca) - set(cb))), "new": sorted(map(str, set(cb) - set(ca))),
                                  "changed": sorted(str(k) for k in ca if k in cb and ca[k] != cb[k])}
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
