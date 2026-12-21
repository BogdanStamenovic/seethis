# Test workload with an established loopback TCP connection inside the tree: a thread echoes,
# the main loop sends n and checks the echo. On a closed connection it reconnects and logs it.
# Line: n echo-ok|reconnect host
import os, socket, sys, threading, time
port = int(sys.argv[2]); out = open(sys.argv[1], "a", buffering=1)
ls = socket.socket(); ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); ls.bind(("127.0.0.1", port)); ls.listen(4)
def server():
    while True:
        c, _ = ls.accept()
        def echo(c=c):
            try:
                while (d := c.recv(64)):
                    c.sendall(d)
            except OSError:
                pass
        threading.Thread(target=echo, daemon=True).start()
threading.Thread(target=server, daemon=True).start()
cl = socket.create_connection(("127.0.0.1", port)); n = 0
while True:
    n += 1
    try:
        cl.sendall(f"{n}\n".encode()); ok = cl.recv(64) == f"{n}\n".encode()
        out.write(f"{n} {'echo-ok' if ok else 'echo-bad'} {os.uname().nodename}\n")
    except OSError:
        out.write(f"{n} reconnect {os.uname().nodename}\n")
        cl = socket.create_connection(("127.0.0.1", port))
    time.sleep(0.2)
