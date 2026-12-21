# seethis term: a shell that can be moved to another machine (ported from spike/term/term.py).
# Stdlib only, run with -I: the holder is what CRIU dumps, so it must not pull a venv into the image.
#   new NAME [-- CMD...]    start a holder for NAME (default: $SHELL) detached, then attach to it
#   attach NAME|SOCK        interactive client (raw mode); Ctrl-] detaches
#   ls                      holders on this machine
#   freeze SOCK             tell the holder to drop its clients (sent by beam before a dump)
#   holder SOCK -- CMD...   own the pty master, run CMD on the slave, serve one client at a time on SOCK
#   drive SOCK STEP...      scripted client: send:TEXT  expect:REGEX[@SECS]  sleep:SECS  mark:NAME  screen
#   tdrive SOCK STEP...     the same steps against a tmux server on SOCK (tmux CLI: send-keys, capture-pane),
#                           plus lastline:REGEX (the cursor line of the pane, i.e. the half-typed command)
# The holder keeps the last 256 KiB of output and replays it to every new client (raw bytes, not a
# rendered screen: a full-screen app would need a VT model, see NOTES.md).
# Client -> holder frames: 1 type byte + 4-byte length + payload; i=input, w=winsize "rows cols", d=detach.
# Holder -> client: the raw output stream, replay first.
import errno, fcntl, os, pty, re, select, signal, socket, struct, sys, termios, time, tty

BUF = 256 * 1024


def holder(sock, cmd, master=None):
    """cmd: run it on a new pty. master: adopt an existing pty master (a program restored onto it
    by beam); then there is no child, and the holder ends when the program closes the pty."""
    pid = None
    if master is None:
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
            c.settimeout(0.5)
            try:
                first = c.recv(5, socket.MSG_PEEK)
            except OSError:
                first = b""
            c.settimeout(None)
            if first[:1] == b"F":
                # a freezer, not a viewer: drop the current client, ack and close
                if cli:
                    try:
                        cli.sendall(b"\r\n[seethis: this terminal is being moved; reattach with `seethis term attach`]\r\n")
                    except OSError:
                        pass
                drop()
                try:
                    c.sendall(b"k")
                except OSError:
                    pass
                c.close()
                continue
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
                elif t == b"F":
                    # beam is about to dump us: a connected client is a unix peer outside the tree,
                    # which CRIU cannot move. Tell it why, then drop it; the freezer gets "k".
                    try:
                        cli.sendall(b"\r\n[seethis: this terminal is being moved; reattach with `seethis term attach`]\r\n")
                        cli.sendall(b"\x00SEETHIS-FROZEN")
                    except OSError:
                        pass
                    drop()
                    break
    try:
        os.unlink(sock)
    except OSError:
        pass
    if pid:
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

    def winch(*_):
        rows, cols = os.get_terminal_size(fd)
        try:
            s.sendall(frame(b"w", f"{rows} {cols}".encode()))
        except OSError:
            pass

    winch()
    signal.signal(signal.SIGWINCH, winch)
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    try:
        while True:
            try:
                r, _, _ = select.select([fd, s], [], [])
            except InterruptedError:
                continue
            if s in r:
                d = s.recv(65536)
                if not d:
                    break
                os.write(1, d.replace(b"\x00SEETHIS-FROZEN", b""))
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


def sockdir():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "seethis-term")


def resolve(name):
    return name if "/" in name else os.path.join(sockdir(), name + ".sock")


def freeze(sock, timeout=3.0):
    s = connect(sock)
    s.settimeout(timeout)
    s.sendall(frame(b"F", b""))
    ok = s.recv(1) == b"k"
    s.close()
    return ok


def new(name, cmd, cwd=None):
    os.makedirs(sockdir(), mode=0o700, exist_ok=True)
    sock = resolve(name)
    if os.path.exists(sock):
        try:
            connect(sock).close()
            raise SystemExit(f"seethis term: {name} is already running; attach with `seethis term attach {name}`")
        except OSError:
            os.unlink(sock)
    env = {k: v for k, v in os.environ.items() if k not in ("SSH_AUTH_SOCK", "TMUX", "TMUX_PANE")}
    # SSH_AUTH_SOCK is dropped: an ssh holding an agent connection is tied to a process outside the
    # tree, and the dump would fail (spike/term/NOTES.md, finding 7)
    env["SEETHIS_TERM"] = name
    pid = os.fork()
    if pid == 0:
        os.setsid()
        if cwd:
            os.chdir(cwd)
        dn = os.open(os.devnull, os.O_RDWR)
        for f in (0, 1, 2):
            os.dup2(dn, f)
        # the system python, not a venv's: the holder is dumped, and B must be able to map the same interpreter
        py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
        os.execve(py, [py, "-I", os.path.abspath(__file__), "holder", sock, "--", *cmd], env)
    for _ in range(100):
        if os.path.exists(sock):
            return sock
        time.sleep(0.02)
    raise SystemExit("seethis term: the holder did not start")


def ls():
    d = sockdir()
    out = []
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith(".sock"):
            out.append(f[:-5])
    return out


if __name__ == "__main__":
    m = sys.argv[1]
    if m == "new":
        name = sys.argv[2]
        cmd = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [os.environ.get("SHELL", "/bin/bash"), "-i"]
        sock = new(name, cmd)
        if sys.stdin.isatty():
            attach(sock)
        else:
            print(sock)
    elif m == "ls":
        print("\n".join(ls()))
    elif m == "freeze":
        sys.exit(0 if freeze(resolve(sys.argv[2])) else 1)
    elif m == "holder":
        if len(sys.argv) >= 5 and sys.argv[3] == "--adopt-fd":
            holder(sys.argv[2], [], master=int(sys.argv[4]))
        else:
            i = sys.argv.index("--")
            holder(sys.argv[2], sys.argv[i + 1:])
    elif m == "attach":
        attach(resolve(sys.argv[2]))
    elif m == "drive":
        drive(sys.argv[2], sys.argv[3:])
    elif m == "tdrive":
        tdrive(sys.argv[2], sys.argv[3:])
