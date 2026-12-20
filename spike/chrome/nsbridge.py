# TCP bridge from inside a netns to the root netns, without routes or NAT: the listening socket is created
# inside NS (setns), the outgoing connections are made from the root netns. Lets a browser in an isolated
# netns reach exactly one server and nothing else (no Google background traffic, no other sockets to move).
# Usage (root): nsbridge.py NS LISTEN_IP PORT TARGET_IP TARGET_PORT
import os, socket, sys, threading
ns, lip, lport, tip, tport = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], int(sys.argv[5])
root = os.open("/proc/self/ns/net", os.O_RDONLY)
fd = os.open(f"/run/netns/{ns}", os.O_RDONLY); os.setns(fd, os.CLONE_NEWNET)
ls = socket.socket(); ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); ls.bind((lip, lport)); ls.listen(64)
os.setns(root, os.CLONE_NEWNET)
def pump(a, b):
    try:
        while (d := a.recv(65536)): b.sendall(d)
    except OSError: pass
    for s in (a, b):
        try: s.shutdown(socket.SHUT_RDWR)
        except OSError: pass
while True:
    c, _ = ls.accept()
    try: u = socket.create_connection((tip, tport), timeout=10); u.settimeout(None)
    except OSError: c.close(); continue
    threading.Thread(target=pump, args=(c, u), daemon=True).start(); threading.Thread(target=pump, args=(u, c), daemon=True).start()
