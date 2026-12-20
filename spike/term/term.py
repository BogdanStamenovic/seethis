# Minimal pty holder + attach clients for spike 4 (stdlib only, so the dumped holder needs no venv).
#   holder SOCK -- CMD...   own the pty master, run CMD on the slave, serve one client at a time on SOCK
#   attach SOCK             interactive client (raw mode); Ctrl-] detaches
#   drive SOCK STEP...      scripted client: send:TEXT  expect:REGEX[@SECS]  sleep:SECS  mark:NAME  screen
#   tdrive SOCK STEP...     the same steps against a tmux server on SOCK (tmux CLI: send-keys, capture-pane),
#                           plus lastline:REGEX (the cursor line of the pane, i.e. the half-typed command)
# The holder keeps the last 256 KiB of output and replays it to every new client (raw bytes, not a
# rendered screen: a full-screen app would need a VT model, see NOTES.md).
# Client -> holder frames: 1 type byte + 4-byte length + payload; i=input, w=winsize "rows cols", d=detach.
# Holder -> client: the raw output stream, replay first.
import errno, fcntl, os, pty, re, select, signal, socket, struct, sys, termios, time, tty

BUF = 256 * 1024


def holder(sock, cmd):
    pid, master = pty.fork()
    if pid == 0:
        os.execvp(cmd[0], cmd)
    try:
        os.unlink(sock)
    except FileNotFoundError:
        pass
    ls = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ls.bind(sock)
    ls.listen(1)
    buf = bytearray()
    cli, pend = None, b""

    def drop():
        nonlocal cli, pend
        if cli:
            cli.close()
        cli, pend = None, b""

    while True:
        rl = [master, ls] + ([cli] if cli else [])
        try:
            r, _, _ = select.select(rl, [], [], 1.0)
        except InterruptedError:
            continue
        if master in r:
            try:
                d = os.read(master, 65536)
            except OSError:
                d = b""
            if not d:
                break
            buf += d
            del buf[:-BUF]
            if cli:
                try:
                    cli.sendall(d)
                except OSError:
                    drop()
        if ls in r:
            c, _ = ls.accept()
            drop()
            cli = c
            try:
                cli.sendall(bytes(buf))
            except OSError:
                drop()
        if cli and cli in r:
            try:
                d = cli.recv(65536)
            except OSError:
                d = b""
            if not d:
                drop()
                continue
            pend += d
            while len(pend) >= 5:
                t, n = pend[0:1], struct.unpack("!I", pend[1:5])[0]
                if len(pend) < 5 + n:
                    break
                p, pend = pend[5:5 + n], pend[5 + n:]
                if t == b"i":
                    os.write(master, p)
                elif t == b"w":
                    rows, cols = map(int, p.split())
                    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                elif t == b"d":
                    drop()
                    break
    try:
        os.unlink(sock)
    except OSError:
        pass
    os.waitpid(pid, 0)


def frame(t, p):
    return t + struct.pack("!I", len(p)) + p


def connect(sock):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(sock)
    return s


def attach(sock):
    s = connect(sock)
    fd = sys.stdin.fileno()
    rows, cols = os.get_terminal_size(fd)
    s.sendall(frame(b"w", f"{rows} {cols}".encode()))
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    try:
        while True:
            r, _, _ = select.select([fd, s], [], [])
            if s in r:
                d = s.recv(65536)
                if not d:
                    break
                os.write(1, d)
            if fd in r:
                d = os.read(fd, 4096)
                if b"\x1d" in d:
                    s.sendall(frame(b"d", b""))
                    break
                s.sendall(frame(b"i", d))
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        print("\r\n[detached]")


ANSI = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[=>]|\r")


def drive(sock, steps):
    t0 = time.time()
    s = connect(sock)
    s.sendall(frame(b"w", b"40 200"))
    got, pos = bytearray(), 0

    def pump(timeout):
        r, _, _ = select.select([s], [], [], timeout)
        if r:
            d = s.recv(65536)
            if not d:
                raise SystemExit("holder closed the connection")
            got.extend(d)

    for st in steps:
        k, _, v = st.partition(":")
        if k == "send":
            s.sendall(frame(b"i", v.encode().decode("unicode_escape").encode()))
        elif k == "expect":
            pat, _, to = v.rpartition("@") if "@" in v else (v, "", "10")
            rx, end = re.compile(pat.encode()), time.time() + float(to)
            while True:
                m = rx.search(ANSI.sub(b"", bytes(got)), pos)
                if m:
                    pos = m.end()
                    print(f"[{time.time():.3f}] matched {pat!r}", flush=True)
                    break
                if time.time() > end:
                    print(f"EXPECT-TIMEOUT {pat!r}; screen tail:\n{ANSI.sub(b'', bytes(got))[-600:].decode(errors='replace')}", flush=True)
                    sys.exit(1)
                pump(0.02)
        elif k == "sleep":
            end = time.time() + float(v)
            while time.time() < end:
                pump(end - time.time())
        elif k == "mark":
            print(f"MARK {v} {time.time():.3f}", flush=True)
        elif k == "screen":
            pump(0.2)
            print("----- screen (replay + live, escapes stripped) -----")
            print(ANSI.sub(b"", bytes(got)).decode(errors="replace"))
            print("-----")
    s.sendall(frame(b"d", b""))
    s.close()
    print(f"drive done in {time.time() - t0:.3f} s")


def tdrive(sock, steps):
    import subprocess
    t0, tm = time.time(), ["tmux", "-S", sock]

    def cap():
        r = subprocess.run(tm + ["capture-pane", "-p", "-J", "-S", "-"], capture_output=True, text=True)
        if r.returncode:
            raise SystemExit(f"capture-pane failed: {r.stderr.strip()}")
        return r.stdout

    base = ""  # expect = a new occurrence since the last send (capture-pane has no stream offset)
    for st in steps:
        k, _, v = st.partition(":")
        if k == "send":
            base = cap()
            subprocess.run(tm + ["send-keys", "-l", v.encode().decode("unicode_escape")], check=True)
        elif k in ("expect", "lastline"):
            pat, _, to = v.rpartition("@") if "@" in v else (v, "", "10")
            rx, end = re.compile(pat), time.time() + float(to)
            while True:
                c = cap()
                if k == "expect":
                    ok = len(rx.findall(c)) > len(rx.findall(base))
                else:
                    ok = bool(rx.fullmatch(c.rstrip("\n").rsplit("\n", 1)[-1]))
                if ok:
                    print(f"[{time.time():.3f}] {k} {pat!r}", flush=True)
                    break
                if time.time() > end:
                    print(f"EXPECT-TIMEOUT {k} {pat!r}; pane tail:\n{c.rstrip()[-600:]}", flush=True)
                    sys.exit(1)
                time.sleep(0.02)
        elif k == "sleep":
            time.sleep(float(v))
        elif k == "mark":
            print(f"MARK {v} {time.time():.3f}", flush=True)
        elif k == "screen":
            print("----- pane (tmux capture-pane, full history) -----")
            print(cap().rstrip())
            print("-----")
    print(f"tdrive done in {time.time() - t0:.3f} s")


if __name__ == "__main__":
    m = sys.argv[1]
    if m == "holder":
        i = sys.argv.index("--")
        holder(sys.argv[2], sys.argv[i + 1:])
    elif m == "attach":
        attach(sys.argv[2])
    elif m == "drive":
        drive(sys.argv[2], sys.argv[3:])
    elif m == "tdrive":
        tdrive(sys.argv[2], sys.argv[3:])
