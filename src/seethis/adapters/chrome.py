"""Chrome for seethis: two ways to move a browser.

1. Chrome inside a movable session (`seethis chrome [URL]`): a Chrome started with the flags CRIU
   needs, inside a seethis session (own netns with NAT, IPC ns, Xvnc, subreaper). The session
   provider moves the whole tree; this module adds the Chrome-specific hooks the session provider
   calls (see session.py `_app`): pre_dump captures every tab's state over DevTools, and
   post_restore checks every tab, recovers a hung one (new tab, same URL, state re-applied), and
   re-applies anything a tab lost.

2. chrome-carry (ChromeCarryProvider): a normal Chrome on a real desktop (GPU, Wayland, sandbox)
   cannot be frozen. It is captured over DevTools when it has a debugging port, closed gracefully,
   its profile is carried (caches pruned) together with the cookie key, and B starts Chrome with
   --restore-last-session and re-applies form values, scroll and media position.

Why each odd flag is there is written next to it; see also spike/chrome/NOTES.md.
"""
from __future__ import annotations

import base64
import glob
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time

if __package__ in (None, ""):  # run as a script by sudo/nsenter: make `seethis` importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from seethis.adapters import cdp  # noqa: E402

HERE = os.path.abspath(__file__)
SRC = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
DEVTOOLS_PORT = 9222  # inside the session's own netns, so sessions never collide
STATE_ROOT = os.path.expanduser(os.environ.get("SEETHIS_CHROME_DIR", "~/.local/state/seethis/chrome"))

# Directories in a profile that Chrome regenerates; not worth carrying.
PRUNE = ["Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache", "GrShaderCache",
         "GraphiteDawnCache", "ShaderCache", "component_crx_cache", "optimization_guide_model_store",
         "Safe Browsing", "OnDeviceHeadSuggestModel", "screen_ai", "OptGuideOnDeviceModel",
         "SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort", "Crashpad",
         "BrowserMetrics", "segmentation_platform", "Service Worker/CacheStorage"]


def chrome_binary() -> str:
    """The real binary, not the google-chrome wrapper (the wrapper injects ~/.config/chrome-flags.conf)."""
    for c in (os.environ.get("SEETHIS_CHROME"), "/opt/google/chrome/chrome", shutil.which("chromium"),
              "/usr/lib/chromium/chromium"):
        if c and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError("no Chrome found (/opt/google/chrome/chrome); set SEETHIS_CHROME")


def session_argv(profile: str, urls: list[str], extra: list[str] | None = None) -> list[str]:
    return [chrome_binary(), f"--user-data-dir={profile}",
            # CRIU cannot dump nested pid namespaces, which is what the sandbox's zygote is.
            "--no-sandbox",
            # A GPU device fd cannot be frozen; compositing and video decode run in software.
            "--disable-gpu",
            # The session's X server is Xvnc; Wayland/X of the host are not reachable.
            "--ozone-platform=x11",
            # v10 cookies (fixed key): the profile needs no keyring on the other machine.
            "--password-store=basic",
            "--no-first-run", "--no-default-browser-check",
            # pre_dump/post_restore talk to it; the port lives in the session's private netns.
            f"--remote-debugging-port={DEVTOOLS_PORT}",
            # no session-restore bubble or "Chrome didn't shut down correctly" after a move
            "--disable-session-crashed-bubble", "--hide-crash-restore-bubble",
            # Chrome's on-device model service picked the host GPU over Vulkan in the prototype
            "--disable-features=OptimizationGuideOnDeviceModel,OnDeviceModelPerformanceParams,WebGPUService",
            *JIT_FLAGS(), *(extra or []), *urls]


def JIT_FLAGS() -> list[str]:  # noqa: N802
    """V8 in a movable session. V8 allocates a memory protection key (pkey_alloc) and later calls
    pkey_mprotect(..., key); criu restores the memory but not the key allocation, so after a plain restore
    that call fails with EINVAL and V8's CHECK kills the renderer (SIGTRAP; the tab just hangs). Found
    2026-12-21 with gdb + strace -Z on a restored renderer (Chrome 157, Ryzen 5 5600 = PKU).
    seethis' rootops now records the keys at the dump and re-allocates them in every restored process
    (beam-core, 2026-12-21): 20/20 send-style cycles with PKU on passed (13-15 processes' keys restored per
    cycle, 0 crash dumps, hot-loop and wasm canaries OK), so Chrome runs unmodified by default.
    Fallbacks if a machine cannot give keys back (the restore then fails and A keeps its copy):
    SEETHIS_CHROME_JIT=nopku -> --no-memory-protection-keys (JIT + wasm, no PKU hardening of JIT memory;
    20/20 too), =jitless -> interpreter only (hot JS ~9x slower, no wasm)."""
    mode = os.environ.get("SEETHIS_CHROME_JIT", "")
    if mode == "jitless":
        return ["--js-flags=--jitless"]
    if mode == "nopku":
        return ["--js-flags=--no-memory-protection-keys"]
    return []


def session_env(profile: str) -> dict:
    return {"SEETHIS_APP": "chrome", "SEETHIS_CHROME_PROFILE": profile,
            # crashpad writes to $CHROME_CONFIG_HOME/google-chrome/Crash Reports, by default the user's real
            # ~/.config/google-chrome even with --user-data-dir; keep it next to the session's profile
            "CHROME_CONFIG_HOME": os.path.join(os.path.dirname(profile), "config"),
            "VK_ICD_FILENAMES": "/nonexistent.json",
            # GSettings over dconf maps $XDG_RUNTIME_DIR/dconf/user; in-memory settings keep that file out of the tree
            "GSETTINGS_BACKEND": "memory",
            # the ibus input-method client puts an inotify watch on ~/.config/ibus/bus; that path need not
            # exist on B and criu cannot restore a watch on a missing path. The simple IM has no watch.
            "GTK_IM_MODULE": "gtk-im-context-simple", "XMODIFIERS": "@im=none", "QT_IM_MODULE": "compose"}


def start_session(urls: list[str], name: str | None = None, extra: list[str] | None = None,
                  audio: bool = False) -> dict:
    from seethis import session
    sid = secrets.token_hex(3)
    profile = os.path.join(STATE_ROOT, f"s-{sid}", "profile")
    os.makedirs(profile, exist_ok=True)
    m = session.start(session_argv(profile, urls or ["about:blank"], extra), gui=True,
                      name=name or "chrome", env=session_env(profile), **({"audio": True} if audio else {}))
    return m


# --- talking to a Chrome inside a session netns -------------------------------------------------------------

def _in_netns(netns_path: str, op: str, arg: dict, timeout: float = 120) -> dict:
    """Run one DevTools operation inside the session's netns (its port is only reachable there)."""
    # `timeout` INSIDE sudo: killing sudo on our own timeout left the root python orphaned, still holding a
    # DevTools connection (and blocking the next run's evaluate on the same tab)
    cmd = ["timeout", "-k", "3", str(int(timeout)), "nsenter", f"--net={netns_path}", sys.executable, "-I", HERE,
           "_ns", op, json.dumps(arg)]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 15)
    if r.returncode != 0:
        raise RuntimeError(f"chrome {op}: " + ("timed out" if r.returncode in (124, 137) else r.stderr.strip()[-400:]))
    return json.loads(r.stdout)


def _ns_op(op: str, arg: dict) -> dict:
    port = arg.get("port", DEVTOOLS_PORT)
    if op == "snapshot":
        return capture_all(port)
    if op == "verify":
        return verify_and_repair(port, arg["state"], arg.get("frozen_at"), media=arg.get("media", False))
    if op == "full":  # tests: everything compared before/after (cookies, storage, history, page state)
        return cdp.snapshot(port, arg.get("extra"))
    if op == "eval":
        return {"value": cdp.evaluate(port, arg["tid"], arg["expr"])}
    if op == "history":
        return cdp.history(port, arg["tid"])
    if op == "cookies":
        return {"n": len(cdp.cookies(port))}
    if op == "eval1":  # one try, short socket timeout (diagnostics)
        return {"value": cdp.evaluate(port, arg["tid"], arg["expr"], tries=1, ws_timeout=8)}
    if op == "restore_tabs":
        if not cdp.wait_up(port, 30):
            raise RuntimeError("Chrome in the session did not open DevTools")
        return {"applied": restore_tabs(port, arg["state"])}
    if op == "pages":
        return {"pages": cdp.pages(port)}
    raise SystemExit(2)


def capture_all(port: int, per_tab_timeout: float = 8) -> dict:
    """Per-tab state for the move. A tab that does not answer is recorded with url only."""
    out = {"t": time.time(), "tabs": []}
    if not cdp.wait_up(port, 5):
        out["error"] = "devtools not reachable"
        return out
    for t in cdp.pages(port):
        e = {"id": t["id"], "url": t["url"], "title": t["title"]}
        if t["url"].startswith(("http:", "https:", "file:")):
            try:
                e["history"] = cdp.history(port, t["id"])
                e["page"] = cdp.capture_tab(port, t["id"], tries=12)
            except Exception as ex:  # noqa: BLE001 - a busy tab must not stop the move
                e["error"] = str(ex)[:200]
        out["tabs"].append(e)
    return out


def _alive(port: int, tid: str, secs: float = 6) -> bool:
    try:
        ws = cdp.WS(f"ws://127.0.0.1:{port}/devtools/page/{tid}", timeout=secs)
        try:
            # a real round trip through the page's main thread, not just the DevTools agent
            v = ws.call("Runtime.evaluate", expression="[document.readyState, 1+1]", returnByValue=True)["result"].get("value")
            return bool(v) and v[1] == 2
        finally:
            ws.close()
    except Exception:  # noqa: BLE001
        return False


MEDIA_JS = r"""(() => [...document.querySelectorAll('video, audio')].map(m => ({t: m.currentTime, paused: m.paused,
  ready: m.readyState, src: !!(m.currentSrc || m.src), err: !!m.error,
  ytErr: !!(document.querySelector('.ytp-error') && document.querySelector('.ytp-error').offsetParent)})))()"""


def _media_broken(port: int, tab: dict) -> str | None:
    """A tab whose media was playing at the freeze: is it broken now (not merely buffering)?"""
    want = [m for m in ((tab.get("page") or {}).get("media") or []) if not m.get("paused")]
    if not want:
        return None
    try:
        # want_url: a tab the user has navigated since is theirs now, and so is a check that cannot run
        now = cdp.evaluate(port, tab["id"], MEDIA_JS, tries=4, ws_timeout=8, want_url=tab["url"]) or []
    except Exception:  # noqa: BLE001
        return None
    if not now:
        return "media element gone"
    for m in now:
        if m["err"] or m["ytErr"]:
            return "player error"
        if not m["src"] or (m["ready"] == 0 and m["t"] == 0):
            return "media unloaded"
    if max(m["t"] for m in now) < min(m["t"] for m in want) - 1:
        return "media time fell back"
    return None


def verify_and_repair(port: int, state: dict, frozen_at: float | None = None, media: bool = False) -> dict:
    """After a restore: every tab captured before the freeze must answer. A hung tab (seen with a
    playing YouTube video, 1 run in 4) is replaced by a fresh tab on the same URL with the captured
    state re-applied: form fields, scroll, focus, media position (advanced by nothing: the video
    resumes where it was frozen). Its back/forward history is lost, which is reported."""
    rep = {"ok": [], "repaired": [], "lost": [], "browser": False}
    if not cdp.wait_up(port, 20):
        return rep
    rep["browser"] = True
    live = {p["id"]: p for p in cdp.pages(port)}
    for tab in state.get("tabs", []):
        if tab["id"] in live and _alive(port, tab["id"]):
            bad = _media_broken(port, tab) if media else None
            if not bad:
                rep["ok"].append(tab["url"])
                continue
            # the page answers but its player gave up (seen: YouTube "Something went wrong" after the restore
            # reset its media connections, 1 hop in 5): reload in place and put the media back
            try:
                ws = cdp.WS(f"ws://127.0.0.1:{port}/devtools/page/{tab['id']}", timeout=10)
                ws.call("Page.reload", ignoreCache=False)
                ws.close()
                time.sleep(1)
                applied = cdp.apply_tab(port, tab["id"], tab["page"], want_url=tab["url"])
                rep["repaired"].append({"url": tab["url"], "why": bad, "how": "reload", "applied": applied})
            except Exception as ex:  # noqa: BLE001
                rep["lost"].append({"url": tab["url"], "why": bad, "error": str(ex)[:200]})
            continue
        if not tab["url"].startswith(("http:", "https:", "file:")):
            continue
        try:
            if tab["id"] in live:
                try:
                    b = cdp.browser(port)
                    b.s.settimeout(10)
                    b.call("Target.closeTarget", targetId=tab["id"])
                    b.close()
                except Exception:  # noqa: BLE001
                    pass
            nid = cdp.open_tab(port, tab["url"])
            applied = cdp.apply_tab(port, nid, tab["page"]) if tab.get("page") else None
            rep["repaired"].append({"url": tab["url"], "applied": applied})
        except Exception as ex:  # noqa: BLE001
            rep["lost"].append({"url": tab["url"], "error": str(ex)[:200]})
    return rep


# --- hooks the session provider calls for a session whose env has SEETHIS_APP=chrome -------------------------

def session_target_meta(rec: dict, meta: dict) -> None:
    """Add Chrome's needs to the session's Target meta: the profile is carried whole (most of its files
    are not open at the dump), caches excepted."""
    prof = (rec.get("env") or {}).get("SEETHIS_CHROME_PROFILE")
    if prof:
        meta["carry_dirs"] = sorted(set(meta.get("carry_dirs", []) + [os.path.dirname(prof)]))
        meta["carry_exclude"] = sorted(set(meta.get("carry_exclude", []) + PRUNE))
        meta["app"] = "chrome"
        # a Chrome image can be unrestorable (an fd in flight in a unix socket queue at the dump): on a failed
        # move, thaw the stopped original instead of restoring it from that image
        meta["rollback"] = "thaw"


def session_pre_dump(meta: dict) -> None:
    try:
        meta["chrome_state"] = _in_netns(meta["netns_path"], "snapshot", {}, timeout=60)
    except Exception as e:  # noqa: BLE001 - state capture is a nice-to-have; the move still works without it
        meta["chrome_state"] = {"error": str(e)[:300], "tabs": []}
    meta["chrome_frozen_at"] = time.time()


def session_verify(meta: dict, pid: int) -> dict:
    st = meta.get("chrome_state") or {"tabs": []}
    rep = _in_netns(f"/run/netns/{meta['netns']}", "verify", {"state": st, "frozen_at": meta.get("chrome_frozen_at")},
                    timeout=180)
    if not rep.get("browser"):
        raise RuntimeError("Chrome's DevTools did not come back after the restore")
    return rep


def session_post_commit(meta: dict, pid: int) -> dict:
    """B, after the commit resumed the tree: verify ran before the pause and the resume, so check every tab
    again ~2 s after the resume (reported in the move's output), then leave a detached watchdog that checks
    at ~10 s and ~20 s and writes RUN_DIR/chrome-watch.log. A dead tab is reopened with its captured state."""
    st = {"state": meta.get("chrome_state") or {"tabs": []}, "frozen_at": meta.get("chrome_frozen_at"), "media": True}
    nsp = f"/run/netns/{meta['netns']}"
    time.sleep(2)
    rep = _in_netns(nsp, "verify", st, timeout=120)
    try:
        arg = json.dumps({"netns": nsp, "log": os.path.join(meta["run_dir"], "chrome-watch.log"), "pid": pid, **st})
        subprocess.Popen([sys.executable, "-I", HERE, "_watch", arg], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:  # noqa: BLE001
        pass
    return rep


def _watch(arg: dict) -> None:
    t0 = time.time()
    with open(arg["log"], "a") as f:
        for at in (10, 20):
            time.sleep(max(0, at - (time.time() - t0)))
            # anything entered into the session's netns keeps it "in use" for the helper's reaper and for gc:
            # never enter one whose tree has ended (stopped by the user or a test, session-9d 2026-12-21)
            if arg.get("pid") and not os.path.exists(f"/proc/{arg['pid']}"):
                f.write(json.dumps({"t": time.time(), "after_s": at, "skipped": "session ended"}) + "\n")
                return
            try:
                rep = _in_netns(arg["netns"], "verify", {"state": arg["state"], "frozen_at": arg.get("frozen_at"), "media": True},
                                timeout=45)
            except Exception as e:  # noqa: BLE001
                rep = {"error": str(e)[:200]}
            f.write(json.dumps({"t": time.time(), "after_s": at, **rep}) + "\n")
            f.flush()


# --- chrome-carry ---------------------------------------------------------------------------------------------

def _cmdline(pid: int) -> list[str]:
    try:
        raw = open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace")
    except OSError:
        return []
    argv = raw.split("\0")
    if argv and argv[-1] == "":
        argv.pop()
    # Chrome's zygotes and helpers rewrite their title into ONE space-joined string (no NULs): split it,
    # or "--type=zygote" and "--user-data-dir=" hide inside argv[0]
    if len(argv) == 1 and " --" in argv[0]:
        argv = argv[0].split(" ")
    return argv


def _flag(argv: list[str], name: str) -> str | None:
    for a in argv:
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


def find_browsers() -> list[dict]:
    """Chrome browser processes (not renderers/helpers) of this user."""
    out = []
    uid = os.getuid()
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        pid = int(p)
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            continue
        if not exe.endswith(("/chrome", "/chromium")):
            continue
        argv = _cmdline(pid)
        if any(a.startswith("--type=") for a in argv):
            continue
        if _automation(pid, argv):
            continue  # a test runner's browser (Playwright, puppeteer, ...): it belongs to that runner
        if "/.local/state/seethis/chrome/s-" in (_flag(argv, "--user-data-dir") or ""):
            continue  # Chrome inside a seethis session: the session provider moves it whole
        try:
            # a Chrome restored into a pid namespace of its own is a moved session (also one chrome-carry put
            # there, whose profile path is not s-*): its numbers are not ours to signal, its port not ours to reach
            if os.readlink(f"/proc/{pid}/ns/pid") != os.readlink("/proc/self/ns/pid"):
                continue
        except OSError:
            continue
        env = {}
        try:
            for kv in open(f"/proc/{pid}/environ", "rb").read().split(b"\0"):
                k, _, v = kv.decode(errors="replace").partition("=")
                if k in ("SEETHIS_SESSION", "SEETHIS_APP", "DISPLAY", "WAYLAND_DISPLAY", "HOME",
                         "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
                    env[k] = v
        except OSError:
            pass
        udd = _flag(argv, "--user-data-dir") or os.path.join(env.get("HOME", os.path.expanduser("~")),
                                                             ".config/google-chrome")
        port = _flag(argv, "--remote-debugging-port")
        if not port:
            try:  # Chrome writes the actual port here when debugging is on (also for port 0)
                port = open(os.path.join(udd, "DevToolsActivePort")).read().split()[0]
            except (OSError, IndexError):
                port = None
        out.append({"pid": pid, "exe": exe, "argv": argv, "udd": os.path.abspath(udd),
                    "port": int(port) if port else None, "env": env,
                    "store": _flag(argv, "--password-store") or "auto"})
    return out


AUTOMATION_FLAGS = ("--headless", "--remote-debugging-pipe", "--enable-automation", "--test-type")
AUTOMATION_DIRS = ("playwright_", "puppeteer_dev_", ".org.chromium.Chromium.", "chromedriver")
RUNNERS = ("node", "npm", "npx", "pytest", "playwright", "chromedriver", "jest", "vitest")


def _automation(pid: int, argv: list[str]) -> bool:
    if any(a.split("=")[0] in AUTOMATION_FLAGS for a in argv):
        return True
    udd = _flag(argv, "--user-data-dir") or ""
    if any(x in udd for x in AUTOMATION_DIRS):
        return True
    p = pid
    for _ in range(8):  # ancestors: a browser started by a node/python test runner is not the user's
        try:
            p = int(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[1])
            if p <= 1:
                return False
            comm = open(f"/proc/{p}/comm").read().strip()
        except (OSError, ValueError):
            return False
        if comm in RUNNERS or comm.startswith(("node", "pytest")):
            return True
    return False


def real_profile(udd: str) -> bool:
    """The user's everyday browser profile (as opposed to a test or seethis profile)."""
    home = os.path.expanduser("~")
    real = [os.path.join(home, ".config", d) for d in ("google-chrome", "google-chrome-beta", "google-chrome-unstable",
                                                       "chromium")]
    return any(os.path.abspath(udd) == r or os.path.abspath(udd).startswith(r + "/") for r in real)


def _tree(pid: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                pp = int(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[1])
                kids.setdefault(pp, []).append(int(p))
            except OSError:
                pass
    out, todo = [], [pid]
    while todo:
        x = todo.pop()
        out.append(x)
        todo += kids.get(x, [])
    return out


# Linux os_crypt: v10 = key from the fixed password "peanuts"; v11 = key from the keyring secret
# ("Chrome Safe Storage", libsecret attribute application=chrome). PBKDF2-SHA1, salt "saltysalt",
# 1 iteration, 16 bytes; AES-128-CBC, IV 16 spaces, PKCS7. Plaintext may start with SHA256(host) in
# newer cookie DBs; re-encryption keeps the plaintext bytes as they are, so that does not matter.
ENCRYPTED_COLUMNS = [("Cookies", "cookies", "encrypted_value", "rowid"),
                     ("Login Data", "logins", "password_value", "rowid"),
                     ("Web Data", "credit_cards", "card_number_encrypted", "rowid"),
                     ("Web Data", "token_service", "encrypted_token", "rowid")]


def _key(secret: bytes):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return PBKDF2HMAC(algorithm=hashes.SHA1(), length=16, salt=b"saltysalt", iterations=1).derive(secret)


def _aes(key: bytes, data: bytes, enc: bool) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    c = Cipher(algorithms.AES(key), modes.CBC(b" " * 16))
    if enc:
        p = padding.PKCS7(128).padder()
        d = c.encryptor()
        return d.update(p.update(data) + p.finalize()) + d.finalize()
    d = c.decryptor()
    u = padding.PKCS7(128).unpadder()
    return u.update(d.update(data) + d.finalize()) + u.finalize()


def keyring_secret(dbus_addr: str | None = None, app: str = "chrome") -> bytes | None:
    env = dict(os.environ)
    if dbus_addr:
        env["DBUS_SESSION_BUS_ADDRESS"] = dbus_addr
    r = subprocess.run(["secret-tool", "lookup", "application", app], capture_output=True, env=env, timeout=20)
    return r.stdout if r.returncode == 0 and r.stdout else None


def keyring_store(secret: bytes, dbus_addr: str | None = None, app: str = "chrome") -> None:
    """Create the item the way Chrome does (schema chrome_libsecret_os_crypt_password_v2)."""
    env = dict(os.environ)
    if dbus_addr:
        env["DBUS_SESSION_BUS_ADDRESS"] = dbus_addr
    subprocess.run(["secret-tool", "store", "--label=Chrome Safe Storage", "application", app,
                    "xdg:schema", "chrome_libsecret_os_crypt_password_v2"],
                   input=secret, env=env, check=True, timeout=20, capture_output=True)


def reencrypt_profile(profile: str, old_secret: bytes, new_secret: bytes, new_prefix: bytes = b"v11") -> dict:
    """Re-encrypt every v11 value in the profile's databases from A's key to B's key (or to the fixed
    v10 key, new_prefix=b"v10", for a Chrome that will run with --password-store=basic)."""
    import sqlite3
    ko, kn = _key(old_secret), _key(new_secret)
    counts: dict[str, int] = {}
    for sub in ["Default"] + [os.path.basename(p) for p in glob.glob(os.path.join(profile, "Profile *"))]:
        for dbname, table, col, rid in ENCRYPTED_COLUMNS:
            path = os.path.join(profile, sub, dbname)
            if dbname == "Cookies" and not os.path.exists(path):
                path = os.path.join(profile, sub, "Network", "Cookies")
            if not os.path.exists(path):
                continue
            db = sqlite3.connect(path)
            try:
                rows = db.execute(f"SELECT {rid}, {col} FROM {table}").fetchall()
            except sqlite3.OperationalError:
                db.close()
                continue
            n = 0
            for r, v in rows:
                if v and bytes(v[:3]) == b"v11":
                    plain = _aes(ko, bytes(v[3:]), False)
                    db.execute(f"UPDATE {table} SET {col}=? WHERE {rid}=?", (new_prefix + _aes(kn, plain, True), r))
                    n += 1
            db.commit()
            db.close()
            counts[f"{sub}/{dbname}:{table}"] = n
    return counts


class ChromeCarryProvider:
    """A normal Chrome on a real desktop: capture, close gracefully, carry the profile, restore on B."""
    kind = "chrome-carry"
    criu = False

    def discover(self) -> list:
        from seethis.beam.target import Target
        out = []
        for b in find_browsers():
            if b["env"].get("SEETHIS_SESSION"):
                continue  # inside a movable session: the session provider moves it whole
            pids = _tree(b["pid"])
            ntabs = None
            if b["port"]:
                try:
                    ntabs = len(cdp.pages(b["port"]))
                except Exception:  # noqa: BLE001
                    pass
            how = (f"{ntabs} tabs, DevTools :{b['port']}: tabs, forms, scroll and video time carried"
                   if b["port"] else "no DevTools port: tabs and cookies carried, form contents and video time are not")
            real = real_profile(b["udd"])
            out.append(Target(
                kind="chrome-carry", id=f"chrome-carry:{b['pid']}",
                title=f"Chrome ({'your profile' if real else os.path.basename(b['udd'])})",
                detail=f"{b['udd']} | {how}" + (" | closes your browser here; pick it by id" if real else ""),
                movable=True, root_pid=b["pid"],
                meta={"pids": pids, "udd": b["udd"], "port": b["port"], "argv": b["argv"], "store": b["store"],
                      "env": b["env"], "exe": b["exe"], "real_profile": real}))
        return out

    # A
    def send(self, t, channel) -> None:
        m = t.meta
        # The user's real browser is only carried when it was chosen on purpose: picked in the interactive
        # picker, or named by its exact id (--pick chrome-carry:PID). Never through a search QUERY.
        if m.get("real_profile") and os.environ.get("SEETHIS_PICKED") not in ("interactive", "id") \
                and os.environ.get("SEETHIS_CARRY_REAL") != "1":
            raise RuntimeError(f"{t.id} is your everyday Chrome profile ({m['udd']}); pick it in the picker or with "
                               f"--pick {t.id} to carry it")
        stats: dict = {}
        t0 = time.time()
        state = None
        if m.get("port"):
            try:
                state = capture_all(m["port"])
            except Exception as e:  # noqa: BLE001
                state = {"error": str(e)[:200], "tabs": []}
        stats["capture_s"] = round(time.time() - t0, 3)
        secret = None
        if m["store"] not in ("basic",):
            secret = keyring_secret(m["env"].get("DBUS_SESSION_BUS_ADDRESS"))
        t1 = time.time()
        close_gracefully(m)
        stats["close_s"] = round(time.time() - t1, 3)
        staged = os.path.join("/dev/shm", f"seethis-carry-{os.getpid()}")
        shutil.rmtree(staged, ignore_errors=True)
        try:
            t2 = time.time()
            stage_profile(m["udd"], os.path.join(staged, "profile"))
            stats["stage_s"] = round(time.time() - t2, 3)
            stats["profile_bytes"] = _du(m["udd"])
            stats["staged_bytes"] = _du(staged)
            channel.send_json({"op": "carry", "udd": m["udd"], "state": state, "store": m["store"],
                               "secret": base64.b64encode(secret).decode() if secret else None,
                               "argv": m["argv"], "stats": stats})
            t3 = time.time()
            sd = channel.send_dir([(staged, ".")])  # core's Link: entries in, stats dict out
            stats["wire_bytes"] = sd["wire"] if isinstance(sd, dict) else sd
            stats["send_s"] = round(time.time() - t3, 3)
            reply = channel.recv_json()
        except Exception:
            relaunch_local(m)
            raise
        finally:
            shutil.rmtree(staged, ignore_errors=True)
        if not reply or not reply.get("ok"):
            relaunch_local(m)
            raise RuntimeError(f"B could not start Chrome: {reply}")
        reply.setdefault("stats", {}).update({"a_" + k: v for k, v in stats.items()})
        self.last = reply
        print(json.dumps({"chrome_carry": reply}), file=sys.stderr)

    # B
    def receive(self, meta: dict, channel) -> None:
        msg = channel.recv_json()
        tmp = os.path.join("/dev/shm", f"seethis-carry-in-{os.getpid()}")
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            channel.recv_dir(tmp)
            res = carry_in(msg, os.path.join(tmp, "profile"))
            channel.send_json({"ok": True, **res})
        except Exception as e:  # noqa: BLE001
            channel.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"})
            raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def abort(self, t) -> None:
        if not any(os.path.exists(f"/proc/{p}") for p in [t.root_pid]):
            relaunch_local(t.meta)


def _du(path: str) -> int:
    n = 0
    for d, _, fs in os.walk(path):
        for f in fs:
            try:
                n += os.lstat(os.path.join(d, f)).st_size
            except OSError:
                pass
    return n


def close_gracefully(m: dict, timeout: float = 20) -> str:
    """Browser.close over DevTools when there is a port, else SIGTERM (Chrome handles it as a normal
    quit: session file and cookies are written). Returns how it was closed."""
    pid = int(m["argv"] and m.get("pid") or 0) or None
    pids = m.get("pids") or []
    root = pids[0] if pids else pid
    how = "sigterm"
    if m.get("port"):
        try:
            cdp.close_browser(m["port"])
            how = "devtools"
        except Exception:  # noqa: BLE001
            pass
    if how == "sigterm" and root:
        os.kill(root, signal.SIGTERM)
    end = time.time() + timeout
    while time.time() < end:
        if not root or not os.path.exists(f"/proc/{root}") or open(f"/proc/{root}/stat").read().split()[2] == "Z":
            return how
        time.sleep(0.05)
    raise RuntimeError(f"Chrome {root} did not exit within {timeout} s")


def stage_profile(udd: str, dst: str) -> None:
    def ignore(d, names):
        rel = os.path.relpath(d, udd)
        out = []
        for n in names:
            p = n if rel == "." else os.path.join(rel, n)
            if n in PRUNE or p in PRUNE or any(p.endswith("/" + x) for x in PRUNE):
                out.append(n)
        return out
    shutil.copytree(udd, dst, symlinks=True, ignore=ignore)


def _carry_env() -> dict:
    """B-side overrides (tests): env, or a JSON file the test harness writes. Keys: dbus (session bus of
    the keyring to use), target (desktop|session), flags (extra Chrome flags)."""
    f = os.path.join(STATE_ROOT, "carry-env.json")
    try:
        cfg = json.load(open(f))
    except (OSError, ValueError):
        cfg = {}
    for k in ("dbus", "target", "flags"):
        v = os.environ.get(f"SEETHIS_CARRY_{k.upper()}")
        if v:
            cfg[k] = v
    return cfg


def desktop_env() -> dict | None:
    """The environment of this user's graphical session (from gnome-shell or another compositor), or
    None on a headless machine."""
    uid = os.getuid()
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            if os.stat(f"/proc/{p}").st_uid != uid:
                continue
            comm = open(f"/proc/{p}/comm").read().strip()
            if comm not in ("gnome-shell", "kwin_wayland", "sway", "Hyprland", "gnome-session-b", "xfce4-session"):
                continue
            env = {}
            for kv in open(f"/proc/{p}/environ", "rb").read().split(b"\0"):
                k, _, v = kv.decode(errors="replace").partition("=")
                if k in ("WAYLAND_DISPLAY", "DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY",
                         "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP"):
                    env[k] = v
            if env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"):
                return env
        except OSError:
            continue
    return None


V10_SECRET = b"peanuts"  # Chrome's fixed os_crypt password for --password-store=basic on Linux


def carry_in(msg: dict, staged_profile: str) -> dict:
    """B: put the profile in place, fix the cookie key, start Chrome (on B's desktop if it has one, else
    inside a movable session), re-apply page state."""
    t0 = time.time()
    cfg = _carry_env()
    udd = msg["udd"]
    if os.path.exists(udd) and os.listdir(udd):
        # never overwrite a profile that lives here already (it could be B's own browser)
        udd = os.path.join(STATE_ROOT, f"carried-{secrets.token_hex(3)}", "profile")
    os.makedirs(os.path.dirname(udd), exist_ok=True)
    shutil.move(staged_profile, udd)
    dk = desktop_env()
    target = cfg.get("target") or ("desktop" if dk else "session")
    secret = base64.b64decode(msg["secret"]) if msg.get("secret") else None
    keyinfo: dict = {"a_store": msg["store"], "target": target}
    flags = [a for a in msg["argv"][1:] if a.startswith("--") and not a.startswith(
        ("--user-data-dir", "--remote-debugging-port", "--restore-last-session", "--password-store",
         "--ozone-platform", "--enable-features=UseOzonePlatform"))]
    flags += cfg.get("flags", "").split() if isinstance(cfg.get("flags"), str) else cfg.get("flags", [])
    if target == "session":
        # no keyring in a session (no D-Bus): move every v11 value to the fixed v10 key
        if secret:
            keyinfo["key"] = "v11 -> v10 (basic store, the session has no keyring)"
            keyinfo["rows"] = reencrypt_profile(udd, secret, V10_SECRET, b"v10")
        _clean_singletons(udd)
        m = start_session_profile(udd, flags + ["--restore-last-session", "--autoplay-policy=no-user-gesture-required"])
        t_up = time.time()
        rep = _in_netns(f"/run/netns/{m['netns']}", "restore_tabs", {"state": msg.get("state") or {"tabs": []}},
                        timeout=240)
        return {"udd": udd, "session": m["id"], "vnc": m["vnc"], "key": keyinfo, "applied": rep["applied"],
                "stats": {"b_start_s": round(t_up - t0, 3), "b_total_s": round(time.time() - t0, 3)}}
    env = dict(os.environ)
    env.update(dk or {})
    dbus = cfg.get("dbus") or env.get("DBUS_SESSION_BUS_ADDRESS")
    if dbus:
        env["DBUS_SESSION_BUS_ADDRESS"] = dbus
    store = msg["store"]
    if secret:
        mine = keyring_secret(dbus)
        if mine is None:
            keyring_store(secret, dbus)  # B had no Chrome key: A's becomes B's, nothing to rewrite
            keyinfo["key"] = "stored A's key in B's keyring (B had none)"
        elif mine != secret:
            keyinfo["key"] = "re-encrypted v11 for B's key"
            keyinfo["rows"] = reencrypt_profile(udd, secret, mine)
        else:
            keyinfo["key"] = "same key on both"
        flags.append("--password-store=" + (store if store not in ("auto",) else "gnome-libsecret"))
    else:
        flags.append("--password-store=basic")
    if env.get("WAYLAND_DISPLAY"):
        flags.append("--ozone-platform=wayland")
    port = _free_port()
    _clean_singletons(udd)
    argv = [_b_chrome(msg["argv"][0]), f"--user-data-dir={udd}", f"--remote-debugging-port={port}",
            "--restore-last-session", "--autoplay-policy=no-user-gesture-required", *flags]
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env=env, start_new_session=True)
    if not cdp.wait_up(port, 30):
        raise RuntimeError("Chrome on B did not open its DevTools port")
    t_up = time.time()
    applied = restore_tabs(port, msg.get("state") or {"tabs": []})
    return {"udd": udd, "pid": proc.pid, "port": port, "key": keyinfo, "applied": applied,
            "stats": {"b_start_s": round(t_up - t0, 3), "b_total_s": round(time.time() - t0, 3)}}


def _clean_singletons(udd: str) -> None:
    for n in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            os.unlink(os.path.join(udd, n))
        except OSError:
            pass


def _b_chrome(a_exe: str) -> str:
    if not os.environ.get("SEETHIS_CHROME") and os.access(a_exe, os.X_OK):
        return a_exe
    return chrome_binary()


def start_session_profile(udd: str, extra: list[str]) -> dict:
    from seethis import session
    return session.start(session_argv(udd, [], extra), gui=True, name="chrome", env=session_env(udd))


def _free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def restore_tabs(port: int, state: dict, wait: float = 30) -> list:
    """Match restored tabs to captured ones by URL and re-apply page state. Tabs that session restore did
    not bring back are opened."""
    want = [t for t in state.get("tabs", []) if t.get("url", "").startswith(("http:", "https:", "file:"))]
    end = time.time() + wait
    have: list[dict] = []
    while time.time() < end:
        have = cdp.pages(port)
        if len([p for p in have if p["url"].startswith(("http:", "https:", "file:"))]) >= len(want):
            break
        time.sleep(0.25)
    used: set[str] = set()
    out = []
    for t in want:
        match = next((p for p in have if p["id"] not in used and p["url"] == t["url"]), None)
        if match is None:
            tid = cdp.open_tab(port, t["url"])
            how = "opened"
        else:
            tid = match["id"]
            how = "restored"
        used.add(tid)
        r = {"url": t["url"], "how": how}
        if t.get("page"):
            try:
                r["applied"] = cdp.apply_tab(port, tid, t["page"], want_url=None)
            except Exception as e:  # noqa: BLE001
                r["error"] = str(e)[:200]
        out.append(r)
    return out


def relaunch_local(m: dict) -> None:
    """A, after a failed carry: start the original Chrome again on its own profile (session restore)."""
    if any(os.path.exists(f"/proc/{p}") for p in (m.get("pids") or [])[:1]):
        return
    argv = [a for a in m["argv"] if not a.startswith("--restore-last-session")] + ["--restore-last-session"]
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def cli(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="seethis chrome", description="start Chrome inside a movable session")
    ap.add_argument("--name")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--audio", action="store_true", help="sound through an in-session PulseAudio that moves along")
    ap.add_argument("urls", nargs="*")
    a, extra = ap.parse_known_args(argv)
    extra = [x for x in extra if x != "--"]
    m = start_session(a.urls, a.name, extra, audio=a.audio)
    if a.json:
        print(json.dumps(m))
    else:
        print(f"chrome in session {m['id']} ({m['name']}), VNC {m['vnc']} (seethis view {m['id']}); "
              f"move it with: seethis send HOST {m['name']}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "_ns":
        print(json.dumps(_ns_op(sys.argv[2], json.loads(sys.argv[3]))))
    elif len(sys.argv) > 1 and sys.argv[1] == "_watch":
        _watch(json.loads(sys.argv[2]))
    else:
        sys.exit(cli(sys.argv[1:]))
