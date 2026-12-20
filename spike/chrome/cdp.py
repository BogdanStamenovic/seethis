# Minimal Chrome DevTools Protocol client, stdlib only (no websocket package on the spike venvs).
# Usage:
#   cdp.py PORT wait [SECS]              wait until the DevTools endpoint answers
#   cdp.py PORT open URL                 open a new tab
#   cdp.py PORT eval TARGET_ID EXPR      evaluate in a page, print the JSON value
#   cdp.py PORT state                    JSON: tabs (url, title, #who text, localStorage) + all cookies
#   cdp.py PORT close                    Browser.close (graceful: flushes cookies and the session file)
import base64, json, os, socket, struct, sys, time, urllib.request

class WS:
    def __init__(self, url):
        hostport, path = url[len("ws://"):].split("/", 1)
        h, p = hostport.split(":")
        self.s = socket.create_connection((h, int(p)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        buf = b""
        while b"\r\n\r\n" not in buf: buf += self.s.recv(1)
        if b" 101 " not in buf.split(b"\r\n")[0]: raise RuntimeError(buf.decode(errors="replace"))
        self.n = 0
    def _recvn(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c: raise EOFError
            b += c
        return b
    def send(self, obj):
        data = json.dumps(obj).encode(); mask = os.urandom(4); L = len(data)
        hdr = bytes([0x81]) + (bytes([0x80 | L]) if L < 126 else bytes([0x80 | 126]) + struct.pack("!H", L) if L < 65536
                               else bytes([0x80 | 127]) + struct.pack("!Q", L))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
    def recv(self):
        msg = b""
        while True:
            b0, b1 = self._recvn(2); L = b1 & 0x7F
            if L == 126: L = struct.unpack("!H", self._recvn(2))[0]
            elif L == 127: L = struct.unpack("!Q", self._recvn(8))[0]
            msg += self._recvn(L)
            if b0 & 0x80: return json.loads(msg)
    def call(self, method, **params):
        self.n += 1; self.send({"id": self.n, "method": method, "params": params})
        while True:
            m = self.recv()
            if m.get("id") == self.n:
                if "error" in m: raise RuntimeError(m["error"])
                return m.get("result", {})

def http(port, path, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    return json.loads(urllib.request.urlopen(req, timeout=10).read())

def page_eval(port, tid, expr, tries=80, want_url=None):
    # a restored tab may still be navigating; wait for document.readyState, retry on "target navigated"
    for i in range(tries):
        try:
            ws = WS(f"ws://127.0.0.1:{port}/devtools/page/{tid}")
            # a lazily restored tab first shows an empty initial document that is already "complete"
            rs = ws.call("Runtime.evaluate", expression="[document.readyState, location.href]", returnByValue=True)["result"].get("value")
            if not rs or rs[0] != "complete" or (want_url and rs[1] != want_url):
                raise RuntimeError(f"loading {rs}")
            r = ws.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
            v = r.get("result", {}).get("value")
            if v is None: raise RuntimeError("no value")
            return v
        except (RuntimeError, OSError, EOFError):
            if i == tries - 1: raise
            time.sleep(0.25)

def state(port):
    tabs = []
    for t in http(port, "/json/list"):
        if t["type"] != "page": continue
        if not t["url"].startswith("http"):  # about:blank has an opaque origin: localStorage access throws
            tabs.append({"url": t["url"], "title": t["title"]}); continue
        v = page_eval(port, t["id"], "({who: (document.getElementById('who')||{}).innerText || null,"
                      " ls: Object.assign({}, localStorage), ss: Object.assign({}, sessionStorage),"
                      " draft: (document.getElementById('draft')||{}).value || null})", want_url=t["url"])
        tabs.append({"url": t["url"], "title": t["title"], **(v or {})})
    b = WS(http(port, "/json/version")["webSocketDebuggerUrl"])
    cookies = [{k: c[k] for k in ("name", "value", "domain", "session", "httpOnly")} for c in b.call("Storage.getCookies")["cookies"]]
    return {"tabs": sorted(tabs, key=lambda t: t["url"]), "cookies": cookies}

if __name__ == "__main__":
    port, cmd = int(sys.argv[1]), sys.argv[2]
    if cmd == "wait":
        end = time.time() + float(sys.argv[3] if len(sys.argv) > 3 else 20)
        while time.time() < end:
            try: http(port, "/json/version"); print("up"); sys.exit(0)
            except Exception: time.sleep(0.05)
        print("timeout"); sys.exit(1)
    elif cmd == "open": print(http(port, "/json/new?" + sys.argv[3], method="PUT")["id"])
    elif cmd == "eval": print(json.dumps(page_eval(port, sys.argv[3], sys.argv[4])))
    elif cmd == "state": print(json.dumps(state(port), indent=1))
    elif cmd == "shot":  # cdp.py PORT shot TARGET_ID OUT.png: proves the renderer + GPU process still draw
        ws = WS(f"ws://127.0.0.1:{port}/devtools/page/{sys.argv[3]}")
        ws.call("Page.bringToFront")
        data = base64.b64decode(ws.call("Page.captureScreenshot", format="png")["data"])
        open(sys.argv[4], "wb").write(data); print(f"screenshot {len(data)} bytes")
    elif cmd == "close":
        try: WS(http(port, "/json/version")["webSocketDebuggerUrl"]).call("Browser.close")
        except EOFError: pass
        print("closed")
