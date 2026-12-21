"""Minimal Chrome DevTools Protocol client (stdlib only) and page-state capture/apply.

Used by both Chrome paths:
- tests of Chrome inside a movable session (state before the freeze == state after the restore),
- chrome-carry, which closes a normal Chrome, carries its profile and then re-applies per-tab state
  (form fields, scroll, focus/caret, video position) that Chrome's own session restore does not keep.

Port in all functions is the DevTools HTTP port on 127.0.0.1 of the caller's network namespace.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
import urllib.request


class WS:
    def __init__(self, url: str, timeout: float = 30):
        hostport, path = url[len("ws://"):].split("/", 1)
        h, p = hostport.rsplit(":", 1)
        self.s = socket.create_connection((h, int(p)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            c = self.s.recv(1)
            if not c:
                raise EOFError("websocket handshake")
            buf += c
        if b" 101 " not in buf.split(b"\r\n")[0]:
            raise RuntimeError(buf.decode(errors="replace"))
        self.n = 0

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass

    def _recvn(self, n: int) -> bytes:
        b = bytearray()
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise EOFError
            b += c
        return bytes(b)

    def send(self, obj) -> None:
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            hdr = bytes([0x81, 0x80 | n])
        elif n < 65536:
            hdr = bytes([0x81, 0x80 | 126]) + struct.pack("!H", n)
        else:
            hdr = bytes([0x81, 0x80 | 127]) + struct.pack("!Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.s.sendall(hdr + mask + masked)

    def recv(self):
        msg = b""
        while True:
            b0, b1 = self._recvn(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._recvn(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._recvn(8))[0]
            msg += self._recvn(n)
            if b0 & 0x80:
                return json.loads(msg)

    def call(self, method: str, **params):
        self.n += 1
        self.send({"id": self.n, "method": method, "params": params})
        while True:
            m = self.recv()
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})


def http(port: int, path: str, method: str = "GET", timeout: float = 10):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def wait_up(port: int, secs: float = 30) -> bool:
    end = time.time() + secs
    while time.time() < end:
        try:
            http(port, "/json/version", timeout=2)
            return True
        except Exception:
            time.sleep(0.05)
    return False


def pages(port: int) -> list[dict]:
    """Normal tabs in Chrome's tab order (json/list is most-recently-activated first, so it is not the
    strip order; Target.getTargets does not give strip order either, so callers sort by url when comparing)."""
    return [t for t in http(port, "/json/list") if t.get("type") == "page" and not t["url"].startswith("devtools://")]


def open_tab(port: int, url: str) -> str:
    return http(port, "/json/new?" + url, method="PUT")["id"]


def evaluate(port: int, tid: str, expr: str, tries: int = 80, want_url: str | None = None, await_promise=True,
             ws_timeout: float = 15):
    """Evaluate expr in tab tid once the page has loaded. A restored tab may still be navigating, and a
    lazily restored background tab first shows an empty, already 'complete' initial document."""
    last = None
    for i in range(tries):
        ws = None
        try:
            ws = WS(f"ws://127.0.0.1:{port}/devtools/page/{tid}", timeout=ws_timeout)
            rs = ws.call("Runtime.evaluate", expression="[document.readyState, location.href]",
                         returnByValue=True)["result"].get("value")
            if not rs or rs[0] != "complete" or (want_url and rs[1] != want_url):
                raise RuntimeError(f"loading {rs}")
            r = ws.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=await_promise)
            if "exceptionDetails" in r:
                raise RuntimeError(f"js: {r['exceptionDetails'].get('exception', {}).get('description')}")
            return r.get("result", {}).get("value")
        except (RuntimeError, OSError, EOFError) as e:
            last = e
            time.sleep(0.25)
        finally:
            if ws:
                ws.close()
    raise RuntimeError(f"evaluate in {tid} failed: {last}")


def browser(port: int) -> WS:
    return WS(http(port, "/json/version")["webSocketDebuggerUrl"])


def cookies(port: int) -> list[dict]:
    b = browser(port)
    try:
        return b.call("Storage.getCookies")["cookies"]
    finally:
        b.close()


def close_browser(port: int) -> None:
    """Browser.close: the graceful path (flushes cookies to SQLite and writes the session file)."""
    try:
        b = browser(port)
        b.call("Browser.close")
    except (EOFError, OSError):
        pass


def history(port: int, tid: str) -> dict:
    ws = WS(f"ws://127.0.0.1:{port}/devtools/page/{tid}")
    try:
        h = ws.call("Page.getNavigationHistory")
        return {"index": h["currentIndex"], "urls": [e["url"] for e in h["entries"]]}
    finally:
        ws.close()


# --- page state ------------------------------------------------------------------------------------------
# One JS function captures what Chrome's session restore loses: form field values (restore keeps some, not
# reliably, and none for script-created forms or contenteditable), scroll, focus + caret, media position.
# Elements are addressed by a CSS path that prefers ids, so it survives a reload of the same page.

CAPTURE_JS = r"""
(() => {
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
  };
  const fields = [];
  for (const el of document.querySelectorAll('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) {
    const t = (el.type || '').toLowerCase();
    if (t === 'file' || t === 'hidden' || t === 'submit' || t === 'button' || t === 'reset' || t === 'image') continue;
    const f = {sel: path(el), tag: el.tagName.toLowerCase(), type: t};
    if (el.isContentEditable && el.tagName !== 'INPUT' && el.tagName !== 'TEXTAREA') {
      f.html = el.innerHTML; if (!f.html) continue;
    } else if (t === 'checkbox' || t === 'radio') {
      if (el.checked === el.defaultChecked) continue; f.checked = el.checked;
    } else if (el.tagName === 'SELECT') {
      const sel = [...el.options].map(o => o.selected);
      if (sel.every((s, i) => s === el.options[i].defaultSelected)) continue; f.selected = sel;
    } else {
      if (el.value === el.defaultValue) continue; f.value = el.value;
    }
    fields.push(f);
  }
  const media = [...document.querySelectorAll('video, audio')].map(m => ({
    sel: path(m), src: m.currentSrc, t: m.currentTime, paused: m.paused, muted: m.muted,
    volume: m.volume, rate: m.playbackRate, ended: m.ended}));
  const a = document.activeElement;
  let focus = null;
  if (a && a !== document.body && a !== document.documentElement) {
    focus = {sel: path(a)};
    try { if (typeof a.selectionStart === 'number') { focus.start = a.selectionStart; focus.end = a.selectionEnd; } } catch (e) {}
  }
  return {url: location.href, title: document.title, scroll: [scrollX, scrollY], fields, media, focus};
})()
"""

APPLY_JS = r"""
(async (st) => {
  const out = {fields: 0, missing: [], media: 0, scroll: false, focus: false};
  const fire = (el) => { el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); };
  for (const f of st.fields) {
    const el = document.querySelector(f.sel);
    if (!el) { out.missing.push(f.sel); continue; }
    if ('html' in f) el.innerHTML = f.html;
    else if ('checked' in f) el.checked = f.checked;
    else if ('selected' in f) f.selected.forEach((s, i) => { if (el.options[i]) el.options[i].selected = s; });
    else el.value = f.value;
    fire(el); out.fields++;
  }
  for (const m of st.media) {
    // a page that builds its player late (YouTube) gets up to 15 s to show its media element
    let el = null;
    for (let i = 0; i < 150 && !(el = document.querySelector(m.sel) || document.querySelector('video')); i++)
      await new Promise(r => setTimeout(r, 100));
    if (!el) { out.missing.push(m.sel); continue; }
    for (let i = 0; i < 150 && el.readyState < 1; i++) await new Promise(r => setTimeout(r, 100));
    el.muted = m.muted; el.volume = m.volume; el.playbackRate = m.rate;
    el.currentTime = m.t;
    if (m.paused) el.pause(); else { try { await el.play(); } catch (e) { out.play_error = String(e); } }
    out.media++;
  }
  if (st.focus) {
    const el = document.querySelector(st.focus.sel);
    if (el) { el.focus({preventScroll: true}); out.focus = true;
      if ('start' in st.focus) try { el.setSelectionRange(st.focus.start, st.focus.end); } catch (e) {} }
  }
  // scroll last: focus and caret placement may scroll the page
  window.scrollTo(st.scroll[0], st.scroll[1]); out.scroll = [scrollX, scrollY];
  return out;
})
"""


def capture_tab(port: int, tid: str, want_url: str | None = None, tries: int = 80) -> dict:
    return evaluate(port, tid, CAPTURE_JS, want_url=want_url, tries=tries)


def apply_tab(port: int, tid: str, st: dict, want_url: str | None = None) -> dict:
    return evaluate(port, tid, f"({APPLY_JS})({json.dumps(st)})", want_url=want_url, tries=120)


def storage(port: int, tid: str, want_url: str | None = None) -> dict:
    return evaluate(port, tid, "({ls: Object.assign({}, localStorage), ss: Object.assign({}, sessionStorage)})",
                    want_url=want_url)


def screenshot(port: int, tid: str, out: str) -> int:
    ws = WS(f"ws://127.0.0.1:{port}/devtools/page/{tid}")
    try:
        ws.call("Page.bringToFront")
        data = base64.b64decode(ws.call("Page.captureScreenshot", format="png")["data"])
    finally:
        ws.close()
    with open(out, "wb") as f:
        f.write(data)
    return len(data)


def snapshot(port: int, extra_js: str | None = None, tries: int = 20) -> dict:
    """Everything the tests compare: per tab url, history, page state, storage, plus cookies. A tab that does
    not answer within ~tries x 0.25 s (plus socket timeouts) is recorded with "error" instead of blocking."""
    tabs = []
    for t in pages(port):
        e = {"id": t["id"], "url": t["url"], "title": t["title"]}
        if t["url"].startswith("http"):
            try:
                e["history"] = history(port, t["id"])
                e["page"] = evaluate(port, t["id"], CAPTURE_JS, want_url=t["url"], tries=tries, ws_timeout=10)
                e["storage"] = evaluate(port, t["id"], "({ls: Object.assign({}, localStorage), ss: Object.assign({}, sessionStorage)})",
                                        want_url=t["url"], tries=tries, ws_timeout=10)
                if extra_js:
                    e["extra"] = evaluate(port, t["id"], extra_js, want_url=t["url"], tries=tries, ws_timeout=10)
            except Exception as ex:  # noqa: BLE001
                e["error"] = str(ex)[:300]
        tabs.append(e)
    return {"t": time.time(), "tabs": tabs,
            "cookies": [{k: c[k] for k in ("name", "value", "domain", "path", "session", "httpOnly")}
                        for c in cookies(port)]}


if __name__ == "__main__":
    import sys
    port, cmd = int(sys.argv[1]), sys.argv[2]
    if cmd == "wait":
        sys.exit(0 if wait_up(port, float(sys.argv[3]) if len(sys.argv) > 3 else 30) else 1)
    elif cmd == "open":
        print(open_tab(port, sys.argv[3]))
    elif cmd == "eval":
        print(json.dumps(evaluate(port, sys.argv[3], sys.argv[4])))
    elif cmd == "snapshot":
        print(json.dumps(snapshot(port, sys.argv[3] if len(sys.argv) > 3 else None), indent=1))
    elif cmd == "close":
        close_browser(port)
    else:
        sys.exit(2)
