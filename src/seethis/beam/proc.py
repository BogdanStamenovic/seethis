"""Read-only inspection of process trees through /proc: what a tree contains,
which files it needs on B, and what would stop CRIU from moving it.

Everything here works as the owning user (no root needed), so `seethis list`
can run without sudo.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
from dataclasses import dataclass, field

UID = os.getuid()


def read(path: str, default: str = "") -> str:
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return default


def cmdline(pid: int) -> list[str]:
    return [a for a in read(f"/proc/{pid}/cmdline").split("\0") if a]


def comm(pid: int) -> str:
    return read(f"/proc/{pid}/comm").strip()


def stat_fields(pid: int) -> list[str]:
    s = read(f"/proc/{pid}/stat")
    if not s:
        return []
    r = s.rindex(")")
    return [s[:s.index(" ")], s[s.index("(") + 1:r]] + s[r + 2:].split()


def start(pid: int) -> int:
    """Start time in clock ticks since boot: with the pid, the identity of a process (pids are reused)."""
    f = stat_fields(pid)
    return int(f[21]) if len(f) > 21 else 0


def starts(pids) -> dict[str, int]:
    return {str(p): start(p) for p in pids}


def same(pid: int, st: int | None) -> bool:
    """pid is alive and (if st is known) is the process that had start time st."""
    s = start(pid)
    return bool(s) and (st is None or s == st)


def under(pid: int, init: int | None) -> bool:
    """pid descends from init (no init: nothing to check)."""
    if not init:
        return True
    p = pid
    for _ in range(64):
        if p == init:
            return True
        if p <= 1:
            return False
        p = ppid(p)
    return False


def ours(pid: int, init: int | None = None, st: int | None = None) -> bool:
    """The process we recorded: same start time, and under the move's pid ns init when there is one."""
    return same(pid, st) and under(pid, init)


def signal_pids(pids, sig: int, starts_: dict | None = None) -> int:
    """Signal each pid that is still the process recorded in starts_ ({str(pid): start}); returns how
    many. Every signal seethis sends to a remembered pid goes through here or through ours(): a pid
    seen inside a pid ns, or one reused since, names a stranger (core-98 ttyjob, session-9d exec)."""
    n = 0
    for p in pids:
        if not same(p, (starts_ or {}).get(str(p))):
            continue
        try:
            os.kill(p, sig)
            n += 1
        except ProcessLookupError:
            pass
    return n


def ppid(pid: int) -> int:
    f = stat_fields(pid)
    return int(f[3]) if f else 0


def pgid_sid(pid: int) -> tuple[int, int]:
    f = stat_fields(pid)
    return (int(f[4]), int(f[5])) if f else (0, 0)


def tty_nr(pid: int) -> int:
    f = stat_fields(pid)
    return int(f[6]) if f else 0


def owner(pid: int) -> int:
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return -1


def all_pids() -> list[int]:
    return [int(d) for d in os.listdir("/proc") if d.isdigit()]


def is_kthread(pid: int) -> bool:
    return not read(f"/proc/{pid}/cmdline") and owner(pid) == 0


def children(pid: int) -> list[int]:
    out: list[int] = []
    try:
        for tid in os.listdir(f"/proc/{pid}/task"):
            out += [int(x) for x in read(f"/proc/{pid}/task/{tid}/children").split()]
    except OSError:
        pass
    return out


def tree(pid: int) -> list[int]:
    """pid and all descendants, root first."""
    out, q = [], [pid]
    while q:
        p = q.pop(0)
        out.append(p)
        q += children(p)
    return out


def ancestors(pid: int) -> list[int]:
    out = []
    while pid > 1:
        pid = ppid(pid)
        if pid:
            out.append(pid)
    return out


def ns(pid: int, kind: str) -> str:
    try:
        return os.readlink(f"/proc/{pid}/ns/{kind}")
    except OSError:
        return ""


def anon_bytes(pid: int) -> int:
    """Private memory a dump has to write (Anonymous in smaps_rollup); the image is about the sum of these."""
    m = re.search(r"^Anonymous:\s+(\d+) kB", read(f"/proc/{pid}/smaps_rollup"), re.M)
    return int(m.group(1)) * 1024 if m else 0


def ns_pid(pid: int) -> int:
    """pid as seen inside its innermost pid ns."""
    m = re.search(r"^NSpid:\s+(.*)$", read(f"/proc/{pid}/status"), re.M)
    return int(m.group(1).split()[-1]) if m else pid


def seethis_pidns(pid: int) -> bool:
    """True if pid lives in a pid ns that seethis made on restore (its init is rootops' reaper).

    Walks up to the ancestor that is pid 1 of its innermost ns. Uses /proc/PID/status (NSpid), always
    readable: the ns links of root-owned or non-dumpable processes (rootops' init, systemd --user) are not."""
    if nspid_depth(pid) < 2:
        return False
    p = pid
    while p > 1:
        if ns_pid(p) == 1:
            a = cmdline(p)
            return any(x.endswith("seethis/beam/rootops.py") for x in a) and any("restore" in x for x in a)
        p = ppid(p)
    return False


def nspid_depth(pid: int) -> int:
    m = re.search(r"^NSpid:\s+(.*)$", read(f"/proc/{pid}/status"), re.M)
    return len(m.group(1).split()) if m else 1


def fds(pid: int) -> dict[int, str]:
    out = {}
    try:
        for fd in os.listdir(f"/proc/{pid}/fd"):
            try:
                out[int(fd)] = os.readlink(f"/proc/{pid}/fd/{fd}")
            except OSError:
                pass
    except OSError:
        pass
    return out


def fd_flags(pid: int, fd: int) -> int:
    m = re.search(r"^flags:\s+([0-7]+)", read(f"/proc/{pid}/fdinfo/{fd}"), re.M)
    return int(m.group(1), 8) if m else 0


def shared_writable_maps(pid: int) -> set[str]:
    """Files mapped MAP_SHARED and writable ("rw-s"): data the program keeps writing (Mesa's shader cache
    index), not a library. They are carried at the freeze, never hashed and staged ahead."""
    out = set()
    for line in read(f"/proc/{pid}/maps").splitlines():
        parts = line.split(None, 5)
        if len(parts) == 6 and parts[1][1] == "w" and parts[1][3] == "s" and parts[5].startswith("/") \
                and not parts[5].endswith(" (deleted)") and not parts[5].startswith("/dev/"):
            out.add(parts[5])
    return out


def mapped_files(pid: int) -> set[str]:
    out = set()
    for line in read(f"/proc/{pid}/maps").splitlines():
        parts = line.split(None, 5)
        if len(parts) == 6 and parts[5].startswith("/") and not parts[5].endswith(" (deleted)") \
                and not (parts[1][1] == "w" and parts[1][3] == "s"):
            out.add(parts[5])
    exe = exe_path(pid)
    if exe:
        out.add(exe)
    return out


def exe_path(pid: int) -> str:
    try:
        e = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""
    return "" if e.endswith(" (deleted)") else e


def cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def rss_kb(pid: int) -> int:
    m = re.search(r"^VmRSS:\s+(\d+)", read(f"/proc/{pid}/status"), re.M)
    return int(m.group(1)) if m else 0


# ------------------------------------------------------------------ sockets

def _unix_table(in_ns_of: int | None = None) -> dict[int, dict]:
    """inode -> {path, peer, type, state} for every unix socket, via ss (peer inodes are only there).
    in_ns_of: list the unix sockets of that process's netns (a session); entering a netns needs root."""
    out: dict[int, dict] = {}
    cmd = ["ss", "-xanH"]
    if in_ns_of and ns(in_ns_of, "net") != ns(os.getpid(), "net"):
        cmd = ["sudo", "-n", "nsenter", f"--net=/proc/{in_ns_of}/ns/net", *cmd]
    try:
        txt = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return out
    for line in txt.splitlines():
        f = line.split()
        if len(f) < 8:
            continue
        try:
            ino, peer = int(f[5]), int(f[7])
        except ValueError:
            continue
        out[ino] = {"type": f[0], "state": f[1], "path": f[4] if f[4] != "*" else "", "peer": peer}
    return out


def _inet_table(in_ns_of: int | None = None) -> dict[int, dict]:
    out: dict[int, dict] = {}
    base = f"/proc/{in_ns_of}/net" if in_ns_of else "/proc/net"
    for proto in ("tcp", "tcp6", "udp", "udp6"):
        for line in read(f"{base}/{proto}").splitlines()[1:]:
            f = line.split()
            if len(f) < 10:
                continue
            out[int(f[9])] = {"proto": proto, "local": _addr(f[1]), "remote": _addr(f[2]), "st": f[3]}
    return out


def _addr(hexaddr: str) -> str:
    ip, port = hexaddr.split(":")
    p = int(port, 16)
    if len(ip) == 8:
        b = bytes.fromhex(ip)[::-1]
        return f"{'.'.join(map(str, b))}:{p}"
    words = [bytes.fromhex(ip[i:i + 8])[::-1].hex() for i in range(0, 32, 8)]
    h = "".join(words)
    return f"[{':'.join(h[i:i + 4] for i in range(0, 32, 4))}]:{p}"


TCP_ESTABLISHED, TCP_LISTEN = "01", "0A"
DISPLAY_RX = re.compile(r"/tmp/\.X11-unix/X\d+|@/tmp/\.X11-unix/X\d+|/wayland-\d+$|/bus$|dbus|/pulse/native|/pipewire-\d+")


@dataclass
class TreeInfo:
    root: int
    pids: list[int]
    blockers: list[str] = field(default_factory=list)   # reasons it cannot move
    warnings: list[str] = field(default_factory=list)   # it moves, but this changes
    mapped: set[str] = field(default_factory=set)       # exe + mapped files (read-only side)
    open_files: dict[str, dict] = field(default_factory=dict)  # path -> {"write": bool}
    cwds: set[str] = field(default_factory=set)
    unix_binds: set[str] = field(default_factory=set)   # paths of unix sockets bound by the tree
    tcp: list[dict] = field(default_factory=list)
    listen_ports: list[str] = field(default_factory=list)
    has_pty: bool = False
    starts: dict = field(default_factory=dict)
    pkeys: dict = field(default_factory=dict)   # pid -> memory protection keys seen in use (smaps)  # str(pid) -> start time, to never signal a reused pid
    ext_tty: bool = False        # some fd/ctty is a terminal whose master is outside the tree
    shell_job: bool = False      # root is not its own session leader
    rss_kb: int = 0
    fsroot: str = ""             # "/proc/ROOT/root" when the tree lives in another mount ns (a restored tree)
    pidns: bool = False          # the tree lives in a pid ns seethis made on restore: dump from inside it

    def fs(self, path: str) -> str:
        """path as this tree sees it, readable from here."""
        return self.fsroot + path


def inspect(root: int, pids: list[int] | None = None, own_netns: bool = False) -> TreeInfo:
    """own_netns: the tree lives in a net namespace of its own (a seethis session); its
    processes must share the root's netns, and sockets are looked up in that netns."""
    pids = pids or tree(root)
    ti = TreeInfo(root, pids)
    ti.starts = starts(pids)
    myns = {k: ns(os.getpid(), k) for k in ("net", "pid", "mnt")}
    if own_netns:
        myns["net"] = ns(root, "net")
    if ns(root, "mnt") and ns(root, "mnt") != myns["mnt"]:
        ti.fsroot = f"/proc/{root}/root"
    if seethis_pidns(root):
        ti.pidns = True
        myns["pid"] = ns(root, "pid")
    unix = inet = None
    inos: dict[int, int] = {}
    ptmx_owned = False
    for p in pids:
        sf = stat_fields(p)
        if not sf or sf[2] in ("Z", "X"):
            continue  # a zombie has no fds/maps/ns left to judge (and /proc shows it as root's); CRIU dumps it as such
        ti.rss_kb += rss_kb(p)
        pk = {int(x) for x in re.findall(r"^ProtectionKey:\s+(\d+)", read(f"/proc/{p}/smaps"), re.M)} - {0}
        if pk:
            ti.pkeys[p] = sorted(pk)
        if owner(p) != UID:
            ti.blockers.append(f"pid {p} ({comm(p)}) belongs to another user")
        if nspid_depth(p) > nspid_depth(root):
            ti.blockers.append(f"{comm(p)} ({p}) runs in a nested PID namespace (a sandbox?); CRIU cannot dump that")
        for k in ("net", "pid"):
            if ns(p, k) and ns(p, k) != myns[k]:
                ti.blockers.append(f"{comm(p)} is in its own {k} namespace (not one seethis made): it cannot move as a plain process tree")
                break
        ti.mapped |= mapped_files(p)
        for f in shared_writable_maps(p):
            ti.open_files.setdefault(f, {"write": True})["write"] = True
        c = cwd(p)
        if c:
            ti.cwds.add(c)
        for fd, t in fds(p).items():
            if t.startswith("socket:["):
                inos[int(t[8:-1])] = p
            elif t.startswith("/dev/dri") or t.startswith("/dev/nvidia") or t.startswith("/dev/kfd"):
                ti.blockers.append(f"{comm(p)} ({p}) has the GPU open ({t}); GPU state cannot be moved by CRIU here")
            elif t == "/dev/ptmx" or t.startswith("/dev/pts/ptmx"):
                ptmx_owned = True
                ti.has_pty = True
            elif t.startswith("/dev/pts/") or t.startswith("/dev/tty"):
                ti.has_pty = True
            elif t.startswith(("/proc/", "/sys/")):
                pass  # pseudo-files (Chrome keeps /proc/self/statm open): criu reopens them, nothing to ship
            elif t.startswith("/") and not t.endswith(" (deleted)"):
                try:
                    st = os.stat(ti.fs(t))
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    w = bool(fd_flags(p, fd) & (os.O_WRONLY | os.O_RDWR))
                    ti.open_files.setdefault(t, {"write": False})["write"] |= w
                elif stat.S_ISCHR(st.st_mode) and not t.startswith(("/dev/null", "/dev/zero", "/dev/urandom", "/dev/random", "/dev/full")):
                    ti.warnings.append(f"{comm(p)} ({p}) has {t} open (a device; it must exist on B)")
        for m in mapped_files(p):
            if m.startswith("/dev/dri") or m.startswith("/dev/nvidia"):
                ti.blockers.append(f"{comm(p)} ({p}) has GPU memory mapped ({m})")
    # terminal: a pty whose master lives outside the tree
    if ti.has_pty and not ptmx_owned:
        ti.ext_tty = True
    if tty_nr(root) and not ptmx_owned:
        ti.ext_tty = True
    _pg, sid = pgid_sid(root)
    if sid != root:
        ti.shell_job = True
    if inos:
        unix, inet = _unix_table(root if own_netns else None), _inet_table(root if own_netns else None)
        tree_inos = set(inos)
        for ino, p in inos.items():
            if ino in unix:
                u = unix[ino]
                if u["state"] == "LISTEN" or (u["path"] and u["peer"] == 0):
                    if u["path"] and not u["path"].startswith("@"):
                        ti.unix_binds.add(u["path"])
                    continue
                if u["peer"] and u["peer"] not in tree_inos:
                    peer = unix.get(u["peer"], {})
                    what = peer.get("path") or u["path"] or "an unnamed socket"
                    if DISPLAY_RX.search(what):
                        why = f"{comm(p)} ({p}) is connected to the desktop ({what}): display/D-Bus/audio connections cannot move"
                    else:
                        why = f"{comm(p)} ({p}) is connected to a process outside the tree via unix socket {what}"
                    ti.blockers.append(why)
            elif ino in inet:
                s = inet[ino]
                if s["proto"].startswith("tcp"):
                    if s["st"] == TCP_LISTEN:
                        ti.listen_ports.append(s["local"])
                        host = s["local"].rsplit(":", 1)[0]
                        if not own_netns and host not in ("0.0.0.0", "127.0.0.1", "[0000:0000:0000:0000:0000:0000:0000:0000]",
                                        "[0000:0000:0000:0000:0000:0000:0000:0001]"):
                            ti.blockers.append(f"{comm(p)} ({p}) listens on {s['local']}, an address only this machine has")
                    elif s["st"] == TCP_ESTABLISHED:
                        ti.tcp.append({"pid": p, **s})
    if ti.pkeys:
        # informational: allocated-but-unused keys (V8 at startup) are not visible here, the dump finds
        # those; either way rootops gives them back before the restored tree runs (CRIU does not)
        ti.warnings.append(f"uses memory protection keys ({len(ti.pkeys)} processes): seethis re-allocates them "
                           "on restore (needs ptrace as root; if that fails the move rolls back)")
    if ti.tcp:
        outside = [t for t in ti.tcp if not t["remote"].startswith("127.")]
        if outside:
            ti.warnings.append(f"{len(ti.tcp)} TCP connection(s) will be closed and must reconnect on B "
                               f"(e.g. {outside[0]['local']} -> {outside[0]['remote']})")
        else:
            ti.warnings.append(f"{len(ti.tcp)} local TCP connection(s) will be closed on B")
    ti.mapped -= {f for f, o in ti.open_files.items() if o["write"]}  # a file both mapped and written is data
    ti.blockers = list(dict.fromkeys(ti.blockers))
    ti.warnings = list(dict.fromkeys(ti.warnings))
    return ti
