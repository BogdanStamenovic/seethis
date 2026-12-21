"""Ask a session's test app for its state (UDP) and, for GUI sessions, hash a screenshot below
the ticking label. Prints one JSON line. Usage: probe.py NS_IP PORT [gui]"""
import hashlib, json, os, socket, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))
ip, port, gui = sys.argv[1], int(sys.argv[2]), "gui" in sys.argv[3:]
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.3)
out = {"host": socket.gethostname()}
for _ in range(100):
    try:
        s.sendto(b"state", (ip, port)); out["state"] = json.loads(s.recv(8192)); break
    except OSError:
        time.sleep(0.05)
if gui:
    from seethis import viewer as V
    c = V.RFB(ip); fb = c.snapshot(); w = c.w; c.close()
    out["shot_sha"] = hashlib.sha256(fb[50 * w * 4:]).hexdigest()
    if len(sys.argv) > 4:
        c = V.RFB(ip); c.type(sys.argv[4]); c.close(); time.sleep(0.5)
        s.sendto(b"state", (ip, port)); out["after_type"] = json.loads(s.recv(8192))["text"]
print(json.dumps(out))
