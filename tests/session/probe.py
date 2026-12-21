"""Ask a session's test app for its state (UDP) and, for GUI sessions, hash a screenshot below
the ticking label (over the session's VNC socket). Prints one JSON line.
Usage: probe.py NS_IP PORT [VNC_SOCKET [TEXT_TO_TYPE]]"""
import hashlib, json, os, socket, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))
ip, port = sys.argv[1], int(sys.argv[2])
vnc = sys.argv[3] if len(sys.argv) > 3 else None
gui = bool(vnc)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.3)
out = {"host": socket.gethostname()}
for _ in range(100):
    try:
        s.sendto(b"state", (ip, port)); out["state"] = json.loads(s.recv(8192)); break
    except OSError:
        time.sleep(0.05)
if gui:
    from seethis import viewer as V
    c = V.RFB(vnc); fb = c.snapshot(); w = c.w; c.close()
    out["shot_sha"] = hashlib.sha256(fb[50 * w * 4:]).hexdigest()
    if os.environ.get("PROBE_PNG"):
        V.png(os.environ["PROBE_PNG"], w, len(fb) // (4 * w), fb)
    if len(sys.argv) > 4:
        c = V.RFB(vnc); c.type(sys.argv[4]); c.close(); time.sleep(0.5)
        s.sendto(b"state", (ip, port)); out["after_type"] = json.loads(s.recv(8192))["text"]
print(json.dumps(out))
