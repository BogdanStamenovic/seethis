# Feasibility test: direct UDP between an easy-NAT side ("home") and a hard/symmetric-NAT side ("roam")
# with no relay. STUN is used only to learn each side's public address; data never touches it.
# roam opens N sockets that all send to home's public endpoint (opening N mappings on roam's NAT);
# home sprays probes at random ports on roam's public IP until one lands on an open mapping.
import os, random, select, socket, struct, sys, time
STUN = ("stun.l.google.com", 19302)

def stun(sock):
    tid = os.urandom(12)
    sock.sendto(struct.pack("!HHI", 1, 0, 0x2112A442) + tid, STUN)
    end = time.time() + 3
    while time.time() < end:
        r, _, _ = select.select([sock], [], [], 0.5)
        if not r: continue
        data, _ = sock.recvfrom(2048)
        if data[8:20] != tid: continue
        i = 20
        while i < len(data):
            t, l = struct.unpack("!HH", data[i:i+4]); v = data[i+4:i+4+l]
            if t == 0x0020:  # XOR-MAPPED-ADDRESS
                port = struct.unpack("!H", v[2:4])[0] ^ 0x2112
                ip = socket.inet_ntoa(struct.pack("!I", struct.unpack("!I", v[4:8])[0] ^ 0x2112A442))
                return ip, port
            i += 4 + l + (-l % 4)
    raise SystemExit("stun failed")

mode = sys.argv[1]
if mode == "home-stun":  # bind, learn public endpoint, then keep socket for the punch (same process)
    port = int(sys.argv[2]); s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", port))
    ip, p = stun(s); print(f"HOME {ip}:{p}", flush=True)
    roam_ip = sys.stdin.readline().strip()  # told by the coordinator
    t0 = time.time(); sent = 0; s.setblocking(False)
    while time.time() - t0 < float(sys.argv[3]):
        for _ in range(64):
            try: s.sendto(b"probe", (roam_ip, random.randint(1024, 65535))); sent += 1
            except BlockingIOError: pass
        r, _, _ = select.select([s], [], [], 0.05)
        if r:
            data, addr = s.recvfrom(2048)
            if data.startswith(b"hello") or data == b"ack":
                s.sendto(b"ack", addr)
                print(f"DIRECT with {addr[0]}:{addr[1]} after {time.time()-t0:.2f} s, {sent} probes, first pkt {data[:5]!r}", flush=True)
                for _ in range(20): s.sendto(b"ack", addr); time.sleep(0.02)
                sys.exit(0)
    print(f"FAIL after {sent} probes", flush=True); sys.exit(1)
elif mode == "roam":
    home_ip, home_port = sys.argv[2].split(":"); home = (home_ip, int(home_port)); n = int(sys.argv[3]); dur = float(sys.argv[4])
    st = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); ip, _ = stun(st); st.close()
    print(f"ROAM {ip}", flush=True)
    socks = []
    for _ in range(n):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", 0)); s.setblocking(False); socks.append(s)
    t0 = time.time()
    while time.time() - t0 < dur:
        for s in socks:
            try: s.sendto(b"hello", home)
            except BlockingIOError: pass
        r, _, _ = select.select(socks, [], [], 0.2)
        for s in r:
            data, addr = s.recvfrom(2048)
            if addr == home:
                for _ in range(5): s.sendto(b"ack", home)
                print(f"DIRECT on local port {s.getsockname()[1]} after {time.time()-t0:.2f} s, got {data!r}", flush=True); sys.exit(0)
    print("FAIL", flush=True); sys.exit(1)
