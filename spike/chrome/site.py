# Local test site for the Chrome carry spike: a login form that sets a server-side session cookie,
# and an app page that writes a token to localStorage. Sessions live in this process only, so a
# page that says "logged in" proves the browser presented a cookie this server issued.
# Usage: site.py HOST PORT LOGFILE
import http.server, json, secrets, sys, time, urllib.parse
HOST, PORT, LOG = sys.argv[1], int(sys.argv[2]), sys.argv[3]
SESSIONS = {}

def log(**kw):
    kw["t"] = round(time.time(), 3)
    with open(LOG, "a") as f: f.write(json.dumps(kw) + "\n")

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def cookies(self):
        out = {}
        for part in self.headers.get("Cookie", "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1); out[k] = v
        return out
    def send(self, code, body, headers=()):
        b = body.encode(); self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers: self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); c = self.cookies(); user = SESSIONS.get(c.get("sid"))
        log(ip=self.client_address[0], method="GET", path=self.path, sid=c.get("sid"), user=user)
        if u.path == "/login":
            return self.send(200, '<title>login</title><form method=post action=/login>'
                             '<input name=user><input name=pw type=password><button>go</button></form>')
        if u.path.startswith("/app"):
            if not user:
                return self.send(401, "<title>NOT LOGGED IN</title><p id=who>NOT LOGGED IN</p>")
            return self.send(200, f'<title>app {u.path} {user}</title><p id=who>LOGGED IN AS {user}</p>'
                             f'<p id=path>{u.path}?{u.query}</p><textarea id=draft></textarea>')
        if u.path == "/whoami":
            return self.send(200 if user else 401, json.dumps({"user": user}))
        self.send(404, "nope")
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        user = form.get("user", ["?"])[0]
        if form.get("pw", [""])[0] != "hunter2":
            log(ip=self.client_address[0], method="POST", path="/login", ok=False); return self.send(403, "bad pw")
        sid = secrets.token_hex(16); SESSIONS[sid] = user
        log(ip=self.client_address[0], method="POST", path="/login", ok=True, sid=sid, user=user)
        # sid persists (Max-Age); sess is a browser-session cookie, kept only if the session is restored
        self.send(303, "", [("Location", "/app/home"), ("Set-Cookie", f"sid={sid}; Max-Age=86400; HttpOnly; Path=/; SameSite=Lax"),
                            ("Set-Cookie", "sess=1; Path=/")])

http.server.ThreadingHTTPServer((HOST, PORT), H).serve_forever()
