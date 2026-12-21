# Network app for session tests. Keeps, for its whole life:
#  - a UDP socket bound at start on 0.0.0.0:47202 that answers "state" (must survive the move),
#  - a connected UDP socket to 1.1.1.1:53 that sends a DNS query every 0.5 s (QUIC-like: the
#    socket stays, the path changes),
#  - a keep-alive TCP connection to example.com:80 with a HEAD request every 0.5 s; when the
#    connection breaks (it is closed on restore) it reconnects and counts that.
import json, os, socket, struct, threading, time
tok = os.urandom(4).hex(); started = time.time()
st = {"token": tok, "pid": os.getpid(), "dns_ok": 0, "dns_fail": 0, "http_ok": 0, "tcp_connects": 0,
      "tcp_errors": 0, "last_http": 0, "last_dns": 0}
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("0.0.0.0", 47202))
st["udp_sock"] = f"{u.getsockname()}"
def dns():
    d = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); d.connect(("1.1.1.1", 53)); d.settimeout(1)
    st["dns_sock"] = f"{d.getsockname()}"
    q = struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0) + b"\x07example\x03com\x00\x00\x01\x00\x01"
    while True:
        try:
            d.send(q); d.recv(512); st["dns_ok"] += 1; st["last_dns"] = time.time()
        except OSError:
            st["dns_fail"] += 1
        time.sleep(0.5)
def http():
    s = None
    while True:
        try:
            if s is None:
                s = socket.create_connection(("example.com", 80), timeout=5); st["tcp_connects"] += 1
            s.sendall(b"HEAD / HTTP/1.1\r\nHost: example.com\r\nConnection: keep-alive\r\n\r\n")
            b = s.recv(4096)
            if not b.startswith(b"HTTP/1.1"): raise OSError("closed")
            st["http_ok"] += 1; st["last_http"] = time.time()
        except OSError:
            st["tcp_errors"] += 1
            try: s and s.close()
            except OSError: pass
            s = None
        time.sleep(0.5)
threading.Thread(target=dns, daemon=True).start(); threading.Thread(target=http, daemon=True).start()
while True:
    data, peer = u.recvfrom(100)
    u.sendto(json.dumps({**st, "now": time.time()}).encode(), peer)
