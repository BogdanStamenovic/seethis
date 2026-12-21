# TCP inside a session: a server on 0.0.0.0:47210 and two clients that ping-pong a counter, one
# over 127.0.0.1 and one over the session's own address. They never reconnect on their own:
# a broken connection is counted as an error and then reopened, so a move that keeps them shows
# connects == 1 and errors == 0. State on UDP 47204.
import json, os, socket, threading, time
st = {"tok": os.urandom(4).hex(), "pid": os.getpid()}
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("0.0.0.0", 47210)); srv.listen()
def serve():
    while True:
        c, _ = srv.accept()
        def echo(c=c):
            try:
                while d := c.recv(64): c.sendall(d)
            except OSError: pass
        threading.Thread(target=echo, daemon=True).start()
threading.Thread(target=serve, daemon=True).start()
def own_ip():
    for line in open("/proc/net/fib_trie"):
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("1.1.1.1", 53)); ip = s.getsockname()[0]; s.close(); return ip
def client(name, host):
    st[name] = {"count": 0, "connects": 0, "errors": 0}
    c = None
    while True:
        try:
            if c is None:
                c = socket.create_connection((host, 47210), timeout=3); st[name]["connects"] += 1
            n = st[name]["count"] + 1
            c.sendall(f"{n}\n".encode())
            if int(c.recv(64)) != n: raise OSError("bad echo")
            st[name]["count"] = n
        except (OSError, ValueError):
            st[name]["errors"] += 1
            try: c and c.close()
            except OSError: pass
            c = None
        time.sleep(0.05)
threading.Thread(target=client, args=("lo", "127.0.0.1"), daemon=True).start()
threading.Thread(target=client, args=("own", own_ip()), daemon=True).start()
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("0.0.0.0", 47204))
while True:
    d, peer = u.recvfrom(64); u.sendto(json.dumps(st).encode(), peer)
