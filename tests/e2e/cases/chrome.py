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


class ChromeSession:
    def __init__(self, name, yt):
        self.name, self.yt = name, yt

    def start(self, h):
        import subprocess
        subprocess.run(["python3", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chrome_ctl.py"), "site"],
                       check=True, capture_output=True)
        ctx = json.loads(h.py("tests/e2e/chrome_ctl.py", "start", SITE, self.yt, timeout=300).strip().splitlines()[-1])
        ctx["pick"] = f"session:{ctx['sid']}"
        return ctx

    def before(self, h, ctx):
        return json.loads(h.py("tests/e2e/chrome_ctl.py", "snap", ctx["sid"], timeout=300))

    def after(self, h, ctx, pre):
        import time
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
        return v["pass"], " | ".join(parts)

    def stop(self, h, ctx):
        h.sh(f"python3 {h.repo}/tests/e2e/chrome_ctl.py stop {ctx['sid']}", check=False)


CASES = [ChromeSession("chrome-session", YT), ChromeSession("chrome-session-local", "")]
