# Prototype-only DNS forwarder (the session runtime has its own): listens on 127.0.0.53:53/udp inside
# netns NAME, forwards each query to the root namespace's resolver 127.0.0.53. Root only.
import os, socket, sys, threading
name = sys.argv[1]
def up(q, addr, srv):
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.settimeout(5)
    try: u.sendto(q, ("127.0.0.53", 53)); srv.sendto(u.recv(65535), addr)
    except OSError: pass
    finally: u.close()
# upstream sockets are created per query in the thread; they must be in the root ns, so keep a root-ns fd
rootns = os.open("/proc/self/ns/net", os.O_RDONLY)
fd = os.open(f"/run/netns/{name}", os.O_RDONLY); os.setns(fd, os.CLONE_NEWNET)
srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); srv.bind(("127.0.0.53", 53))
os.setns(rootns, os.CLONE_NEWNET)  # back to root: per-query upstream sockets are made here
while True:
    q, addr = srv.recvfrom(65535); threading.Thread(target=up, args=(q, addr, srv), daemon=True).start()
