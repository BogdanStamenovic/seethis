"""Chrome cases for tests/e2e/run.py (owner: chrome worker).

chrome-session: Chrome in a movable session with 4 tabs: a playing local webm (the active tab), a playing
  YouTube video (background, started in front first), a login + 3-page history (back once, scroll 800), and a
  half-filled form (text, email, number, textarea, select, multi-select, checkbox, radio, contenteditable,
  focus + caret in the textarea, an in-memory JS token). Verdict by tests/e2e/chrome_check.py: every tab's
  fields/focus/scroll/history/storage/JS token equal, media at >= the frozen time and advancing, cookies equal.
chrome-session-local: the same without YouTube (no internet dependency, smaller image).
"""
import json, os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chrome_check  # noqa: E402

SITE = os.environ.get("E2E_CHROME_SITE", "http://192.168.1.139:47301")
YT = os.environ.get("E2E_CHROME_YT", "https://www.youtube.com/watch?v=aqz-KE-bpKQ")
DEFAULT_SITE = "http://192.168.1.139:47301"


def ensure_site(h):
    """The test site must answer before a Chrome opens it: a dead site gives Chrome's error page, and the tab
    scripts then fail in odd ways (e.g. "Identifier 'n' has already been declared") that read like product bugs.
    Starts the default site here (archserver) if it is down, then checks it from the controller and from h."""
    import subprocess, urllib.request
    if SITE == DEFAULT_SITE:
        subprocess.run(["python3", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chrome_ctl.py"), "site"],
                       check=False, capture_output=True, timeout=120)
    try:
        urllib.request.urlopen(SITE + "/whoami", timeout=5).read()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"test site down: {SITE} does not answer from archserver ({e}); "
                           f"start it with tests/e2e/chrome_ctl.py site, or set E2E_CHROME_SITE") from None
    r = h.sh(f"python3 -c \"import urllib.request; urllib.request.urlopen('{SITE}/whoami', timeout=5).read()\"",
             check=False, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"test site down: {SITE} does not answer from {h.name}: {((r.stderr or '').strip().splitlines() or [''])[-1][-160:]}")


class ChromeSession:
    def __init__(self, name, yt):
        self.name, self.yt = name, yt

    def start(self, h):
        ensure_site(h)
        jit = [f"--jit={os.environ['E2E_CHROME_JIT']}"] if os.environ.get("E2E_CHROME_JIT") is not None else []
        ctx = json.loads(h.py("tests/e2e/chrome_ctl.py", "start", *jit, SITE, self.yt, timeout=300).strip().splitlines()[-1])
        ctx["pick"] = f"session:{ctx['sid']}"
        return ctx

    def before(self, h, ctx):
        return json.loads(h.py("tests/e2e/chrome_ctl.py", "snap", ctx["sid"], timeout=300))

    def after(self, h, ctx, pre):
        import time
        try:  # B's late tab check (and any repair) first: since main d0b7854 it runs after send returns
            late = json.loads(h.py("tests/e2e/chrome_ctl.py", "settle", "50", timeout=90).strip().splitlines()[-1])
        except Exception as e:  # noqa: BLE001
            late = {"error": str(e)[:120]}
        b = json.loads(h.py("tests/e2e/chrome_ctl.py", "snap", ctx["sid"], timeout=300))
        time.sleep(2)
        c = json.loads(h.py("tests/e2e/chrome_ctl.py", "snap", ctx["sid"], timeout=300))
        v = chrome_check.main(pre, b, c)
        parts = []
        for url, t in v["tabs"].items():
            short = url.split("/", 3)[-1][:24]
            bad = [k for k, x in t.items() if x is False]
            med = ";".join(f"{m['before']}->{m['after']}->{m['later']}{'' if m['ok'] else '!'}" for m in t.get("media", []))
            parts.append(f"{short}:{'ok' if t['ok'] else 'FAIL ' + ','.join(bad)}{(' ' + med) if med else ''}")
        parts.append(f"cookies:{'ok' if v['cookies'] else 'FAIL'}")
        app = (((late.get("late") or {}).get("result") or {}).get("app")) or {}
        parts.append("late check: " + (f"{len(app.get('ok', []))} ok, repaired {[r.get('why') for r in app.get('repaired', [])]}"
                                       if app else f"none after {late.get('waited_s', '?')} s {late.get('error', '')}".strip()))
        return v["pass"], " | ".join(parts)

    def stop(self, h, ctx):
        h.sh(f"python3 {h.repo}/tests/e2e/chrome_ctl.py stop {ctx['sid']}", check=False)


CASES = [ChromeSession("chrome-session", YT), ChromeSession("chrome-session-local", "")]


class ChromeCarry:
    """chrome-carry: a NORMAL Chrome (sandbox on, own display, TEST keyring with v11 cookies) is captured over
    DevTools, closed gracefully, its pruned profile carried with the cookie key, and restarted on the destination
    (its desktop if it has one, else a movable session) with --restore-last-session; page state re-applied.
    Verdict: tests/e2e/chrome_carry_check.py (server-side login from B, fields, focus, scroll, history, media)."""
    name = "chrome-carry"

    def start(self, h):
        h.sh(f"python3 {h.repo}/tests/e2e/chrome_carry_ctl.py clean", check=False)
        ensure_site(h)
        out = h.sh(f"cd {h.repo} && python3 tests/e2e/chrome_carry_ctl.py start {SITE}", timeout=180).stdout
        ctx = json.loads(out.strip().splitlines()[-1])
        return ctx

    def before(self, h, ctx):
        return ctx["state"]

    def after(self, h, ctx, pre):
        import time
        snap = lambda: json.loads(h.sh(f"cd {h.repo} && python3 tests/e2e/chrome_carry_ctl.py snap", timeout=240).stdout)
        b = snap(); time.sleep(2); c = snap()
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import chrome_carry_check
        v = chrome_carry_check.main(pre, b, c)
        parts = [f"login:{v['server_login']}", f"on B: {(v.get('found') or {}).get('kind')}"]
        for url, t in v["tabs"].items():
            bad = [k for k, x in t.items() if x is False]
            med = ";".join(f"{m['before']}->{m['after']}->{m['later']}" for m in t.get("media", []))
            parts.append(f"{url.split('/', 3)[-1][:12]}:{'ok' if not bad and not t.get('missing') else 'FAIL ' + ','.join(bad)}"
                         + (f" {med}" if med else ""))
        return v["pass"], " | ".join(parts)

    def repick(self, h, ctx):
        # the carried Chrome is not the chrome-carry:PID target any more: on B it runs in a session (or, on a
        # machine with a desktop, as a new Chrome with another pid), so hop 2 picks what B actually has
        f = json.loads(h.sh(f"cd {h.repo} && python3 tests/e2e/chrome_carry_ctl.py find", timeout=60).stdout.strip().splitlines()[-1])
        if not f:
            raise RuntimeError(f"repick: no carried Chrome found on {h.name}")
        ctx["pick"] = f"session:{f['sid']}" if f["kind"] == "session" else f"chrome-carry:{f['pid']}"

    def stop(self, h, ctx):
        h.sh(f"cd {h.repo} && python3 tests/e2e/chrome_carry_ctl.py clean", check=False)


CASES.append(ChromeCarry())
