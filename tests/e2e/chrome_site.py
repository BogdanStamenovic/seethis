# Test site for the Chrome moves. Serves, from outside the moved tree, so both machines can reach it:
#   /login?user=U    sets a persistent HttpOnly server-side session cookie `sid` and a session cookie `sess`
#   /whoami          "alice" if the sid is known, else "nobody"
#   /form            a form: text, email, number, textarea, select, multi-select, checkbox, radio, contenteditable
#   /video           a <video> on /media.webm (autoplay, loop), id=v
#   /media.webm      the file given on the command line, with HTTP Range support (Chrome streams media by range)
#   /page/N          plain pages for history tests (long, so scroll position means something)
# Every request is logged as one JSON line (time, client ip, path, sid known?).
# usage: chrome_site.py BIND_IP PORT LOGFILE MEDIA_FILE
import http.server, json, os, secrets, socketserver, sys, time, urllib.parse

IP, PORT, LOG, MEDIA = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
SESSIONS: dict[str, str] = {}

FORM = """<!doctype html><title>form</title><body>
<h1>Order form</h1><p id=who>%s</p>
<form id=f onsubmit="return false">
 <input name=name id=name><input name=email id=email type=email><input name=qty id=qty type=number>
 <textarea name=notes id=notes rows=5 cols=60></textarea>
 <select name=size id=size><option>S<option>M<option>L<option>XL</select>
 <select name=extras id=extras multiple><option>gift<option>express<option>insurance</select>
 <label><input type=checkbox name=terms id=terms> terms</label>
 <label><input type=checkbox name=news id=news> news</label>
 <label><input type=radio name=pay value=card id=pay_card> card</label><label><input type=radio name=pay value=cash id=pay_cash> cash</label>
 <div id=rich contenteditable=true style="border:1px solid #888;min-height:3em"></div>
</form>""" + "<p>filler</p>" * 200 + "</body>"

VIDEO = """<!doctype html><title>video</title><body><h1>video</h1>
<video id=v src="/media.webm" autoplay loop controls width=640></video></body>"""


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def sid(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "sid":
                return v
        return None

    def send(self, code, body, ctype="text/html", headers=()):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        sid = self.sid()
        who = SESSIONS.get(sid or "", "nobody")
        with open(LOG, "a") as f:
            f.write(json.dumps({"t": time.time(), "ip": self.client_address[0], "path": self.path, "who": who}) + "\n")
        if u.path == "/login":
            s = secrets.token_hex(8)
            SESSIONS[s] = q.get("user", ["alice"])[0]
            self.send(200, f"<p id=who>LOGGED IN AS {SESSIONS[s]}</p>", headers=[
                ("Set-Cookie", f"sid={s}; Path=/; HttpOnly; Max-Age=86400"), ("Set-Cookie", "sess=1; Path=/")])
        elif u.path == "/whoami":
            self.send(200, who, "text/plain")
        elif u.path == "/form":
            self.send(200, FORM % f"LOGGED IN AS {who}")
        elif u.path == "/video":
            self.send(200, VIDEO)
        elif u.path.startswith("/page/"):
            n = u.path.rsplit("/", 1)[1]
            self.send(200, f"<title>page {n}</title><h1>page {n}</h1>" + "<p>line</p>" * 300)
        elif u.path == "/media.webm":
            size = os.path.getsize(MEDIA)
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].split(",")[0].partition("-")
                start = int(a) if a else size - int(b)
                end = int(b) if a and b else size - 1
            with open(MEDIA, "rb") as f:
                f.seek(start)
                data = f.read(end - start + 1)
            hdr = [("Accept-Ranges", "bytes")]
            if rng:
                hdr.append(("Content-Range", f"bytes {start}-{end}/{size}"))
            self.send(206 if rng else 200, data, "video/webm", hdr)
        else:
            self.send(404, "no")


class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


S((IP, PORT), H).serve_forever()
