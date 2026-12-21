"""Movable sessions: a process tree that CRIU can dump here and restore on another machine.

A session is one tree under a small supervisor (this file, `_root` mode), which is a child
subreaper, so anything its children double-fork stays inside the tree. The tree has:

- its own network namespace with real internet: a veth pair to the host and NAT on the host.
  The in-namespace address (10.97.0.0/16, one /30 per session) is kept on the destination,
  so UDP/QUIC sockets bound to it restore. Established TCP to the outside is closed on
  restore (--tcp-close) and apps reconnect.
- DNS: a host-side helper binds 127.0.0.53:53 (UDP+TCP) *inside* the namespace and forwards
  to the host's resolver. It is not part of the tree; the destination starts its own.
- its own IPC namespace (MIT-SHM between the X server and its clients is dumpable).
- for --gui, its own X server inside the tree: TigerVNC's Xvnc, abstract X socket only (the
  abstract namespace is per network namespace, so nothing global collides), no DRI3
  (`-rendernode /nonexistent`), GL through Mesa llvmpipe. Viewers connect over VNC from
  outside to NS_IP:5900 and are simply cut at the dump; they reconnect after.
- no D-Bus (or a private dbus-daemon in the tree with --dbus), XDG_RUNTIME_DIR and TMPDIR in
  the session's own run dir, so apps do not reach the host's PipeWire, Wayland, keyring.
- stdout/stderr of everything go to the supervisor (a pipe inside the tree) and are kept in
  a 256 KiB ring, served over the control socket. No log file is open in the tree, so there
  is nothing on disk that must be shipped.

The control socket (RUN_DIR/ctl) also lets other code start more processes INSIDE the tree
after the fact: the supervisor forks them (`seethis exec ID -- CMD` / `exec_in()`). That is
the way for adapters to add things to a running session.

Privileged steps (netns, iptables, starting the tree) run as root through `sudo -n`.
This module only imports the stdlib at top level: the supervisor and the root helper run it
as a plain script with `python3 -I`.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import re
import threading
import time

SUBNET = ipaddress.ip_network(os.environ.get("SEETHIS_SESSION_SUBNET", "10.97.0.0/16"))
# netns / veth name prefix. Tests on the shared box set it to their worker tag.
PFX = os.environ.get("SEETHIS_NS_PREFIX", "st")
STATE = os.environ.get("SEETHIS_SESSION_DIR", "/run/seethis/sessions")
VNC_PORT = 5900
AUDIO_PORT = 4713  # on the host side of the veth: the helper's TCP -> host PipeWire/Pulse proxy
CHAIN = "SEETHIS"
RING = 256 * 1024
HERE = os.path.abspath(__file__)

# Software GL everywhere: a GPU device fd in the tree cannot be dumped.
SOFT_GL_ENV = {
    "LIBGL_ALWAYS_SOFTWARE": "1",
    "GALLIUM_DRIVER": "llvmpipe",
    "__GLX_VENDOR_LIBRARY_NAME": "mesa",
    "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json",
    "CUDA_VISIBLE_DEVICES": "",
    # Mesa maps its per-user disk shader cache shared+writable: a file that diverges during a
    # move and that the other machine does not have
    "MESA_SHADER_CACHE_DISABLE": "true",
}
# No input-method framework: IBus/fcitx are host daemons (D-Bus, sockets, inotify watches on
# paths B does not have). GTK and Qt use their built-in compose tables; X has no IM server.
NO_IM_ENV = {"GTK_IM_MODULE": "gtk-im-context-simple", "QT_IM_MODULE": "compose", "XMODIFIERS": "@im=none"}
# GSettings over dconf maps $XDG_RUNTIME_DIR/dconf/user shared into every GTK app
DESKTOP_ENV = {"GSETTINGS_BACKEND": "memory",
               # no accessibility bus and no portals: both are host services outside the tree
               "NO_AT_BRIDGE": "1", "GTK_A11Y": "none", "GDK_DEBUG": "no-portals", "GTK_USE_PORTAL": "0"}
# Without --audio, apps get a null sink instead of failing to connect.
NO_AUDIO_ENV = {"SDL_AUDIODRIVER": "dummy", "ALSOFT_DRIVERS": "null", "PULSE_SERVER": "unix:/nonexistent"}
GPU_FD_PREFIXES = ("/dev/dri/", "/dev/nvidia", "/dev/kfd")


# ---------------------------------------------------------------- small helpers

def sh(*cmd: str, check: bool = True, quiet: bool = False) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}: rc={r.returncode} {r.stderr.strip()}")
    return r


def addrs(k: int) -> tuple[str, str]:
    """(host side, namespace side) of the /30 number k."""
    base = int(SUBNET.network_address) + 4 * k
    return str(ipaddress.ip_address(base + 1)), str(ipaddress.ip_address(base + 2))


def names(sid: str) -> tuple[str, str]:
    """(netns name, host veth name). The record wins: a session keeps the names it was created
    with even when this machine (or this caller) uses another prefix. veth names <= 15 chars."""
    m = read_meta(sid)
    if m and m.get("netns"):
        return m["netns"], m.get("veth") or veth_for(m["netns"])
    return f"{PFX}-{sid}", f"{PFX}{sid}"[:15]


def veth_for(netns: str) -> str:
    pfx, sid = netns.rsplit("-", 1)
    return f"{pfx}{sid}"[:15]


def sess_dir(sid: str) -> str:
    return os.path.join(STATE, sid)


def run_dir(sid: str) -> str:
    return os.path.join(STATE, sid, "run")


def vnc_path(m: dict) -> str:
    return os.path.join(m["run_dir"], "vnc")


def read_meta(sid: str) -> dict | None:
    try:
        with open(os.path.join(sess_dir(sid), "meta.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_meta(meta: dict) -> None:
    d = sess_dir(meta["id"])
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, ".meta.json.tmp")
    with open(tmp, "w") as f:
        json.dump(meta, f, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, os.path.join(d, "meta.json"))


def all_meta() -> list[dict]:
    try:
        ids = sorted(os.listdir(STATE))
    except OSError:
        return []
    return [m for m in (read_meta(i) for i in ids) if m]


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def children_map() -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            with open(f"/proc/{p}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(p))
    return kids


def tree_pids(root: int) -> list[int]:
    kids, out, todo = children_map(), [], [root]
    while todo:
        p = todo.pop()
        out.append(p)
        todo.extend(kids.get(p, []))
    return sorted(out)


def run_tree(rd: str) -> list[list]:
    """[relative dir, mode] for every directory under the run dir, parents first."""
    out = []
    for d, subs, _ in os.walk(rd):
        for sd in sorted(subs):
            p = os.path.join(d, sd)
            try:
                out.append([os.path.relpath(p, rd), os.stat(p).st_mode & 0o7777])
            except OSError:
                pass
    return out


def gpu_fds(pids: list[int]) -> list[str]:
    """GPU device fds in these processes (needs root for other users' fds)."""
    bad = []
    for p in pids:
        try:
            for fd in os.listdir(f"/proc/{p}/fd"):
                try:
                    t = os.readlink(f"/proc/{p}/fd/{fd}")
                except OSError:
                    continue
                if t.startswith(GPU_FD_PREFIXES):
                    bad.append(f"{p}:{t}")
        except OSError:
            pass
    return bad


def netns_inode(path: str) -> int | None:
    try:
        return os.stat(path).st_ino
    except OSError:
        return None


def procs_in_netns(ino: int) -> list[int]:
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                if os.stat(f"/proc/{p}/ns/net").st_ino == ino:
                    out.append(int(p))
            except OSError:
                pass
    return out


def used_slots() -> set[int]:
    used = {m["k"] for m in all_meta()}
    # also anything already routed in our subnet (another tool, a half-cleaned session)
    r = sh("ip", "-4", "-o", "addr", "show", check=False)
    for line in r.stdout.splitlines():
        for w in line.split():
            if "/" in w:
                try:
                    a = ipaddress.ip_address(w.split("/")[0])
                except ValueError:
                    continue
                if a in SUBNET:
                    used.add((int(a) - int(SUBNET.network_address)) // 4)
    return used


# ---------------------------------------------------------------- root side: network

def ensure_nat() -> None:
    """Idempotent: forward + masquerade for the session subnet. FORWARD policy is DROP on our
    machines (docker), so we accept our subnet explicitly in our own chain at the top."""
    net = str(SUBNET)
    if sh("iptables", "-n", "-L", CHAIN, check=False, quiet=True).returncode != 0:
        sh("iptables", "-N", CHAIN)
        sh("iptables", "-A", CHAIN, "-s", net, "-d", net, "-j", "DROP")  # sessions do not see each other
        sh("iptables", "-A", CHAIN, "-s", net, "-j", "ACCEPT")
        sh("iptables", "-A", CHAIN, "-d", net, "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT")
    if sh("iptables", "-C", "FORWARD", "-j", CHAIN, check=False).returncode != 0:
        sh("iptables", "-I", "FORWARD", "1", "-j", CHAIN)
    rule = ["POSTROUTING", "-s", net, "!", "-d", net, "-j", "MASQUERADE"]
    if sh("iptables", "-t", "nat", "-C", *rule, check=False).returncode != 0:
        sh("iptables", "-t", "nat", "-A", *rule)
    with open("/proc/sys/net/ipv4/ip_forward") as f:
        if f.read().strip() != "1":
            with open("/proc/sys/net/ipv4/ip_forward", "w") as w:
                w.write("1")


def net_up(sid: str, k: int) -> None:
    ns, veth = names(sid)
    host_ip, ns_ip = addrs(k)
    if os.path.exists(f"/run/netns/{ns}"):
        raise RuntimeError(f"netns {ns} already exists")
    sh("ip", "netns", "add", ns)
    try:
        sh("ip", "-n", ns, "link", "set", "lo", "up")
        sh("ip", "link", "add", veth, "type", "veth", "peer", "name", "eth0", "netns", ns)
        sh("ip", "addr", "add", f"{host_ip}/30", "dev", veth)
        sh("ip", "link", "set", veth, "up")
        sh("ip", "-n", ns, "addr", "add", f"{ns_ip}/30", "dev", "eth0")
        sh("ip", "-n", ns, "link", "set", "eth0", "up")
        sh("ip", "-n", ns, "route", "add", "default", "via", host_ip)
        ensure_nat()
    except Exception:
        net_down(sid)
        raise


def net_down(sid: str, ns: str | None = None, veth: str | None = None) -> None:
    if not ns:
        ns, veth = names(sid)
    sh("ip", "link", "del", veth, check=False)
    sh("ip", "netns", "del", ns, check=False)


def is_helper(pid: int, sid: str) -> bool:
    """helper_pid is a stored number: if that helper already died, the pid may now be someone else's.
    Signal it only while its cmdline is still this session's helper (start_helper's argv)."""
    try:
        argv = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
    except OSError:
        return False
    return b"_helper" in argv and sid.encode() in argv and argv[argv.index(b"_helper") + 1:][:1] == [sid.encode()]


def start_helper(sid: str) -> int:
    p = subprocess.Popen([sys.executable, "-I", HERE, "_helper", sid], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=open(os.path.join(sess_dir(sid), "helper.log"), "ab"),
                         start_new_session=True)
    return p.pid


def host_resolvers() -> list[str]:
    out = []
    try:
        for line in open("/etc/resolv.conf"):
            w = line.split()
            if len(w) >= 2 and w[0] == "nameserver" and ":" not in w[1]:
                out.append(w[1])
    except OSError:
        pass
    return out or ["127.0.0.53"]


def helper_main(sid: str) -> None:
    """Root, host netns. DNS forwarder bound inside the session netns; removes the netns and the
    record once no process has lived in the netns for a while (session ended or moved away)."""
    ns, _ = names(sid)
    nspath = f"/run/netns/{ns}"
    ino = netns_inode(nspath)
    root_fd = os.open("/proc/self/ns/net", os.O_RDONLY)
    fd = os.open(nspath, os.O_RDONLY)
    os.setns(fd, os.CLONE_NEWNET)
    us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    us.bind(("127.0.0.53", 53))
    ts = socket.socket()
    ts.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ts.bind(("127.0.0.53", 53))
    ts.listen(16)
    os.setns(root_fd, os.CLONE_NEWNET)
    up = host_resolvers()

    def udp_one(data: bytes, peer) -> None:
        for r in up:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(4)
            try:
                s.sendto(data, (r, 53))
                us.sendto(s.recv(65535), peer)
                return
            except OSError:
                continue
            finally:
                s.close()

    def udp_loop() -> None:
        while True:
            data, peer = us.recvfrom(65535)
            threading.Thread(target=udp_one, args=(data, peer), daemon=True).start()

    def pump(a, b) -> None:
        try:
            while d := a.recv(65536):
                b.sendall(d)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def tcp_loop() -> None:
        while True:
            c, _ = ts.accept()
            try:
                u = socket.create_connection((up[0], 53), timeout=5)
                u.settimeout(None)
            except OSError:
                c.close()
                continue
            threading.Thread(target=pump, args=(c, u), daemon=True).start()
            threading.Thread(target=pump, args=(u, c), daemon=True).start()

    threading.Thread(target=udp_loop, daemon=True).start()
    threading.Thread(target=tcp_loop, daemon=True).start()
    meta = read_meta(sid) or {}
    if meta.get("audio"):
        threading.Thread(target=audio_proxy, args=(meta, pump), daemon=True).start()

    # Reaper: the tree is gone (ended, or dumped and moved). A "moving" marker (pre_dump) holds
    # the plumbing for up to MOVE_HOLD so a failed move can restore locally into it.
    empty_since = None
    started = time.time()
    while True:
        time.sleep(2)
        if netns_inode(nspath) != ino:
            return  # someone else tore it down
        n = len(procs_in_netns(ino))
        mk = os.path.join(sess_dir(sid), "moving")
        holding = os.path.exists(mk) and time.time() - os.path.getmtime(mk) < MOVE_HOLD
        if n or holding or time.time() - started < 20:
            empty_since = None
            continue
        empty_since = empty_since or time.time()
        if time.time() - empty_since > 10:
            teardown(sid)
            return


MOVE_HOLD = 600


def sweep_orphans(dry_run: bool) -> dict:
    """Root: sessions whose plumbing outlived the program (batch 7: a move's cleanup on A stopped
    half-way and left helper, netns and run dir). Liveness is "a process in the session's netns",
    never meta.json's pid: after a local rollback the tree runs under new pids while the record
    still names the old root (80c4a3 on 2026-12-21), so judging by pid would kill a live session.
    Removed: no process in the netns, no move marker younger than MOVE_HOLD, older than a minute.
    Only listed: netns that look like ours but have no record here (another SEETHIS_SESSION_DIR, or
    a session mid-move elsewhere), and live sessions whose record names a dead pid."""
    out = {"removed": [], "unknown_netns": [], "stale_pid": []}
    known = set()
    for sid in sorted(os.listdir(STATE)) if os.path.isdir(STATE) else []:
        m = read_meta(sid)
        if not m:
            continue
        ns = m.get("netns") or names(sid)[0]
        known.add(ns)
        ino = netns_inode(f"/run/netns/{ns}")
        n = len(procs_in_netns(ino)) if ino else 0
        mk = os.path.join(sess_dir(sid), "moving")
        holding = os.path.exists(mk) and time.time() - os.path.getmtime(mk) < MOVE_HOLD
        young = time.time() - (m.get("started") or 0) < 60
        if n:
            if m.get("pid") and not os.path.exists(f"/proc/{m['pid']}"):
                out["stale_pid"].append(sid)
            continue
        if holding or young:
            continue
        out["removed"].append(sid)
        if dry_run:
            continue
        hp = m.get("helper_pid")
        if hp and is_helper(hp, sid):
            try:
                os.kill(hp, signal.SIGTERM)
            except OSError:
                pass
        teardown(sid)
    for ns in sorted(os.listdir("/run/netns")) if os.path.isdir("/run/netns") else []:
        if ns not in known and re.fullmatch(r"[a-z]+-[0-9a-f]{6}", ns):
            if unrecorded_dead(ns):
                out["removed"].append(ns)
                if not dry_run:
                    net_down("", ns, veth_for(ns))
            else:
                out["unknown_netns"].append(ns)
    return out


UNRECORDED_HOLD = 3600


def unrecorded_dead(ns: str) -> bool:
    """A netns with no record here is still removed when it is certainly dead seethis plumbing: no
    process in it, its host veth (veth_for) holds an address in SUBNET, and it is older than an hour.
    A failed restore on B before the rollback fixes (laptop bs-2d8577, 03:39 2026-12-21) left one
    that way. The hour keeps B's prepare of a move in flight (record written after the netns) and
    a session of another SEETHIS_SESSION_DIR that is still starting out of reach; no process means
    nothing runs there either way."""
    p = f"/run/netns/{ns}"
    try:
        if time.time() - os.path.getmtime(p) < UNRECORDED_HOLD:
            return False
    except OSError:
        return False
    ino = netns_inode(p)
    if not ino or procs_in_netns(ino):
        return False
    r = sh("ip", "-4", "-o", "addr", "show", "dev", veth_for(ns), check=False)
    for w in r.stdout.split():
        if "/" in w:
            try:
                if ipaddress.ip_address(w.split("/")[0]) in SUBNET:
                    return True
            except ValueError:
                pass
    return False


def pulse_socket(user: str) -> str | None:
    import pwd
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return None
    p = f"/run/user/{uid}/pulse/native"
    return p if os.path.exists(p) else None


def audio_proxy(meta: dict, pump) -> None:
    """Root, host netns: host_ip:4713 (TCP, reachable only from the session) -> the user's
    PipeWire/PulseAudio socket on this machine."""
    ls = socket.socket()
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    for _ in range(50):  # the veth address may still be settling
        try:
            ls.bind((meta["host_ip"], AUDIO_PORT))
            break
        except OSError:
            time.sleep(0.1)
    ls.listen(8)
    while True:
        c, _ = ls.accept()
        path = pulse_socket(meta["user"])
        if not path:
            c.close()
            continue
        u = socket.socket(socket.AF_UNIX)
        try:
            u.connect(path)
        except OSError:
            c.close()
            continue
        threading.Thread(target=pump, args=(c, u), daemon=True).start()
        threading.Thread(target=pump, args=(u, c), daemon=True).start()


def find_pulse_root() -> str | None:
    """Where a pulseaudio daemon is: SEETHIS_PULSE_ROOT, the repo's user-space copy, or the system."""
    for r in (os.environ.get("SEETHIS_PULSE_ROOT"),
              os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "bin", "pa", "root"), "/"):
        if r and os.access(os.path.join(r, "usr/bin/pulseaudio"), os.X_OK):
            return r
    return None


def teardown(sid: str) -> None:
    net_down(sid)
    subprocess.run(["rm", "-rf", "--one-file-system", sess_dir(sid)])


# The session's own mount namespace: /tmp is the run dir's tmp (private, and the same directory
# TMPDIR names), GPU devices are masked. /dev/udmabuf too: llvmpipe (Mesa 26) opens it whenever the user
# may (logind gives the seat user an ACL on a laptop with a local login) and keeps the fd, and CRIU cannot
# dump a udmabuf fd ("Can't dump file N of that type [20660] (chr 10:258)", laptop round 2026-12-21). Behind
# /dev/null its ioctl fails and llvmpipe falls back to plain memory. CRIU never dumps this namespace: the mover runs criu
# inside it, and B's restore mount namespace gets the same mounts from mount_spec().
MOUNT_SCRIPT = """set -e
rd=$1; shift
mount --bind "$rd/tmp" /tmp
[ -d /dev/dri ] && mount -t tmpfs -o size=4k,mode=755 none /dev/dri
for f in /dev/nvidia*; do [ -c "$f" ] && mount --bind /dev/null "$f"; done
[ -c /dev/udmabuf ] && mount --bind /dev/null /dev/udmabuf
set +e
"""


def high_pids() -> None:
    """CRIU restores the same pids, so the destination must have them free. A busy machine has
    its low pids taken by daemons; a freshly booted one hands out low pids to new sessions.
    Starting each session at a random point in the upper half of pid_max makes a clash on the
    destination unlikely. The host's pid counter simply continues from there. (A pid namespace
    per session would remove the problem, but needs CRIU to dump the session's mount namespace.)"""
    try:
        pid_max = int(open("/proc/sys/kernel/pid_max").read())
        if pid_max < 1 << 20:
            return  # small pid space: do not jump around in it
        with open("/proc/sys/kernel/ns_last_pid", "w") as f:
            f.write(str(pid_max // 2 + secrets.randbelow(pid_max * 2 // 5)))
    except OSError:
        pass


def mount_spec(meta: dict) -> dict:
    """The same mounts for the restore mount namespace on B (beam-core applies binds and hide)."""
    rd = meta["run_dir"]
    import stat as st_
    nv = sorted(f"/dev/{n}" for n in os.listdir("/dev")
                if (n.startswith("nvidia") or n == "udmabuf") and st_.S_ISCHR(os.stat(f"/dev/{n}").st_mode))
    return {"binds": [[os.path.join(rd, "tmp"), "/tmp"]] + [["/dev/null", f] for f in nv],
            "hide": ["/dev/dri"]}


# ---------------------------------------------------------------- root side: start a session

def priv_start(spec: dict) -> dict:
    """Root. Create the plumbing and start the tree as spec['uid']. Returns the meta record."""
    used = used_slots()
    nslots = SUBNET.num_addresses // 4
    for _ in range(200):
        k = secrets.randbelow(nslots - 2) + 1
        if k not in used:
            break
    else:
        raise RuntimeError("no free session address")
    sid = spec.get("id") or secrets.token_hex(3)
    if spec.get("audio") and not find_pulse_root():
        raise RuntimeError("--audio needs a pulseaudio daemon (SEETHIS_PULSE_ROOT, bin/pa/root or /usr/bin/pulseaudio)")
    ns, veth = names(sid)
    host_ip, ns_ip = addrs(k)
    uid, gid = spec["uid"], spec["gid"]
    d, rd = sess_dir(sid), run_dir(sid)
    os.makedirs(os.path.join(rd, "tmp"), exist_ok=True)
    os.chmod(d, 0o755)
    for p in (rd, os.path.join(rd, "tmp")):
        os.chown(p, uid, gid)
        os.chmod(p, 0o700)
    meta = {
        "id": sid, "k": k, "netns": ns, "veth": veth, "host_ip": host_ip, "ns_ip": ns_ip,
        "name": spec.get("name") or os.path.basename(spec["cmd"][0]), "cmd": spec["cmd"],
        "gui": spec.get("gui", False), "display": 100 + k if spec.get("gui") else None,
        "geometry": spec.get("geometry", "1280x800"), "dbus": spec.get("dbus", False), "wm": spec.get("wm", True),
        "audio": spec.get("audio", False), "audio_sink": spec.get("audio_sink"), "pulse_root": find_pulse_root() if spec.get("audio") else None,
        "uid": uid, "gid": gid, "user": spec["user"], "home": spec["home"], "cwd": spec.get("cwd"),
        "run_dir": rd, "vnc": os.path.join(rd, "vnc") if spec.get("gui") else None,
        "started": time.time(), "host": socket.gethostname(), "env": spec.get("env", {}),
        "pid": None, "helper_pid": None,
    }
    net_up(sid, k)
    write_meta(meta)
    meta["helper_pid"] = start_helper(sid)
    blob = base64.b64encode(json.dumps(meta).encode()).decode()
    high_pids()
    # setsid -f: the supervisor's parent becomes init, so the dumped tree is exactly the session.
    r = subprocess.run(
        ["nsenter", f"--net=/run/netns/{ns}", "unshare", "--ipc", "--mount", "--propagation", "private",
         "sh", "-c", MOUNT_SCRIPT + ' exec setsid -f "$@"', "sh", rd,
         "setpriv", f"--reuid={uid}", f"--regid={gid}", "--init-groups",
         "env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin",
         sys.executable, "-I", HERE, "_root", blob],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, cwd="/")
    if r.returncode != 0:
        teardown(sid)
        raise RuntimeError(f"start failed: {r.stderr.decode().strip()}")
    ctl = os.path.join(rd, "ctl")
    for _ in range(200):
        if os.path.exists(ctl):
            break
        time.sleep(0.05)
    try:
        st = ctl_call(ctl, {"op": "status"}, timeout=15)
    except Exception as e:
        teardown(sid)
        raise RuntimeError(f"session supervisor did not come up: {e}")
    if st.get("error"):
        raise RuntimeError(st["error"])
    meta["pid"] = st["pid"]
    write_meta(meta)
    return meta


# ---------------------------------------------------------------- the supervisor (tree root)

def child_env(meta: dict, extra: dict | None = None) -> dict:
    rd = meta["run_dir"]
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": meta["home"], "USER": meta["user"],
        "LOGNAME": meta["user"], "LANG": os.environ.get("LANG", "C.UTF-8"), "SHELL": "/bin/bash",
        "XDG_RUNTIME_DIR": rd, "TMPDIR": os.path.join(rd, "tmp"),
        "SEETHIS_SESSION": meta["id"],
        # no host D-Bus: logind inhibitors and the session bus are sockets outside the tree
        "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        "NO_AT_BRIDGE": "1",
        **SOFT_GL_ENV,
        **NO_IM_ENV,
        **DESKTOP_ENV,
        **({} if meta.get("audio") else NO_AUDIO_ENV),
    }
    if meta.get("audio"):
        env["PULSE_SERVER"] = f"unix:{rd}/pulse/native"
    lvp = "/usr/share/vulkan/icd.d/lvp_icd.x86_64.json"
    # no Vulkan GPU either (Chrome's Dawn grabbed the RTX over Vulkan after a restore)
    env["VK_DRIVER_FILES"] = env["VK_ICD_FILENAMES"] = lvp if os.path.exists(lvp) else "/nonexistent.json"
    if meta.get("display"):
        env["DISPLAY"] = f":{meta['display']}"
    env.update(meta.get("env") or {})
    env.update(extra or {})
    return env


class Supervisor:
    def __init__(self, meta: dict):
        self.meta = meta
        self.ring = bytearray()
        self.procs: dict[int, str] = {}   # pid -> role
        self.main_pid = None
        self.exit_code = None
        self.lock = threading.Lock()

    def log(self, b: bytes) -> None:
        with self.lock:
            self.ring += b
            if len(self.ring) > RING:
                del self.ring[: len(self.ring) - RING]

    def spawn(self, argv: list[str], role: str, env_extra: dict | None = None, cwd: str | None = None) -> int:
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.setsid()
                os.dup2(os.open("/dev/null", os.O_RDONLY), 0)
                os.dup2(w, 1)
                os.dup2(w, 2)
                os.closerange(3, 65536)
                try:
                    os.chdir(cwd or self.meta.get("cwd") or self.meta["home"])
                except OSError:
                    os.chdir(self.meta["home"])
                os.execvpe(argv[0], argv, child_env(self.meta, env_extra))
            except BaseException as e:
                os.write(2, f"seethis: exec {argv[0]}: {e}\n".encode())
            os._exit(127)
        os.close(w)
        self.procs[pid] = role
        threading.Thread(target=self._drain, args=(r, role, pid), daemon=True).start()
        return pid

    def _drain(self, fd: int, role: str, pid: int) -> None:
        while True:
            try:
                b = os.read(fd, 65536)
            except OSError:
                break
            if not b:
                break
            self.log(b)
        os.close(fd)

    def start_x(self) -> None:
        m = self.meta
        dpy = m["display"]
        w, h = m["geometry"].split("x")
        args = ["Xvnc", f":{dpy}", "-geometry", f"{w}x{h}", "-depth", "24",
                # VNC only on a unix socket in the user's 0700 run dir (mode 0600): nobody but the
                # user can connect, no password to keep, and the path is the same on B
                "-SecurityTypes", "None", "-rfbport", "-1", "-rfbunixpath", vnc_path(m), "-rfbunixmode", "0600",
                "-AlwaysShared", "-nolisten", "tcp", "-nolisten", "unix",
                # no DRI3: Xvnc would hold /dev/dri/renderD128, which CRIU cannot dump
                "-rendernode", "/nonexistent",
                "-desktop", m["name"]]
        self.spawn(args, "x")
        name = f"@/tmp/.X11-unix/X{dpy}".encode()
        for _ in range(200):
            with open("/proc/net/unix", "rb") as f:
                if name in f.read():
                    return
            time.sleep(0.05)
        raise RuntimeError("Xvnc did not come up:\n" + bytes(self.ring[-2000:]).decode(errors="replace"))

    def start_wm(self) -> None:
        """seethis-wm (wm.py) in the tree: main windows fill the display. It needs python-xlib from
        seethis's venv; without it the session runs unmanaged and the log says why."""
        py = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), ".venv", "bin", "python")
        if not os.access(py, os.X_OK):
            self.log(f"seethis: no window manager: {py} missing\n".encode())
            return
        mark = len(self.ring)
        self.spawn([py, "-I", os.path.join(os.path.dirname(HERE), "wm.py")], "wm")
        for _ in range(60):  # up to 3 s, so the app's first window is already managed
            tail = bytes(self.ring[max(0, mark - 64):])
            if b"seethis-wm: ready" in tail or b"seethis-wm: not started" in tail or b"another window manager" in tail:
                return
            time.sleep(0.05)
        self.log(b"seethis: window manager not ready after 3 s, starting the app anyway\n")

    def start_audio(self) -> None:
        """An in-tree PulseAudio: apps keep their streams with it across a move. Its only link out
        is a tunnel sink over TCP to the host side of the veth (the helper proxies that to the
        host's PipeWire). The TCP is closed on restore and the tunnel reconnects to B's helper."""
        m, rd = self.meta, self.meta["run_dir"]
        root = m["pulse_root"]
        os.makedirs(os.path.join(rd, "pulse"), mode=0o700, exist_ok=True)
        conf = os.path.join(rd, "pulse", "seethis.pa")
        with open(conf, "w") as f:
            f.write(f"""load-module module-native-protocol-unix socket={rd}/pulse/native auth-anonymous=1
load-module module-null-sink sink_name=seethis_null sink_properties=device.description=seethis-null
load-module module-tunnel-sink-new server=tcp:{m['host_ip']}:{AUDIO_PORT} sink_name=seethis_out reconnect_interval_ms=500{(" sink=" + m["audio_sink"]) if m.get("audio_sink") else ""}
load-module module-switch-on-connect
""")
        lib = f"{root}/usr/lib" if root != "/" else "/usr/lib"
        self.spawn([f"{root.rstrip('/')}/usr/bin/pulseaudio", "-n", "--daemonize=no", "--exit-idle-time=-1",
                    "--use-pid-file=no", "--system=no", "--realtime=no", "--high-priority=no", "--log-target=stderr", "--log-level=notice",
                    f"--dl-search-path={lib}/pulseaudio/modules", "-F", conf],
                   "pulseaudio", {"LD_LIBRARY_PATH": f"{lib}:{lib}/pulseaudio:{lib}/pulseaudio/modules", "PULSE_SERVER": ""})
        sock = os.path.join(rd, "pulse", "native")
        for _ in range(100):
            if os.path.exists(sock):
                return
            time.sleep(0.05)
        raise RuntimeError("pulseaudio did not come up:\n" + bytes(self.ring[-2000:]).decode(errors="replace"))

    def start_dbus(self) -> None:
        addr = f"unix:abstract=/seethis/{self.meta['id']}/bus"
        # No service directories: the stock session config activates services on demand, and GTK apps
        # then pull in xdg-document-portal (a FUSE mount via fusermount3) and the AT-SPI bus (whose
        # dbus-broker-launch talks to systemd outside the tree); either makes the session unmovable.
        conf = os.path.join(self.meta["run_dir"], "dbus.conf")
        with open(conf, "w") as f:
            f.write(f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>{addr}</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy>
</busconfig>
""")
        self.spawn(["dbus-daemon", f"--config-file={conf}", "--nofork", "--nopidfile"], "dbus")
        self.meta.setdefault("env", {})["DBUS_SESSION_BUS_ADDRESS"] = addr
        time.sleep(0.2)

    def reap(self) -> None:
        while True:
            try:
                pid, st = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            role = self.procs.pop(pid, "orphan")
            if pid == self.main_pid:
                self.exit_code = os.waitstatus_to_exitcode(st)
                self.log(f"seethis: main process exited with {self.exit_code}\n".encode())
            elif role != "orphan":
                self.log(f"seethis: {role} {pid} exited with {os.waitstatus_to_exitcode(st)}\n".encode())

    def handle(self, req: dict) -> dict:
        op = req.get("op")
        if op == "status":
            # pids as the supervisor sees them: after a restore they are pid-namespace pids, not this
            # machine's. Only start() reads this, before any restore; anything else goes through host_pid().
            return {"pid": os.getpid(), "main": self.main_pid, "procs": self.procs,
                    "exit": self.exit_code, "id": self.meta["id"]}
        if op == "log":
            with self.lock:
                return {"log": bytes(self.ring[-int(req.get("tail", RING)):]).decode(errors="replace")}
        if op == "exec":
            pid = self.spawn(req["argv"], req.get("role", "exec"), req.get("env"), req.get("cwd"))
            return {"pid": pid}
        if op == "stop":
            threading.Thread(target=self.shutdown, daemon=True).start()
            return {"ok": True}
        return {"error": f"unknown op {op}"}

    def shutdown(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            pids = [p for p in tree_pids(os.getpid()) if p != os.getpid()]
            if not pids:
                break
            for p in pids:
                try:
                    os.kill(p, sig)
                except OSError:
                    pass
            for _ in range(30):
                time.sleep(0.1)
                if not [p for p in tree_pids(os.getpid()) if p != os.getpid()]:
                    break
        try:  # opened only now: no file may be open in the tree while it can be dumped
            with open(os.path.join(self.meta["run_dir"], "last.log"), "wb") as f:
                f.write(bytes(self.ring))
        except OSError:
            pass
        os._exit(self.exit_code or 0)

    def serve(self) -> None:
        ctl = os.path.join(self.meta["run_dir"], "ctl")
        try:
            os.unlink(ctl)
        except OSError:
            pass
        ls = socket.socket(socket.AF_UNIX)
        ls.bind(ctl)
        ls.listen(8)
        err = None
        try:
            if self.meta.get("dbus"):
                self.start_dbus()
            if self.meta.get("audio"):
                self.start_audio()
            if self.meta.get("gui"):
                self.start_x()
                if self.meta.get("wm", True):
                    self.start_wm()
            self.main_pid = self.spawn(self.meta["cmd"], "main")
        except Exception as e:  # report through the control socket, then exit
            err = str(e)
        ls.settimeout(0.5)
        while True:
            self.reap()
            if self.exit_code is not None or (err and self.main_pid is None and self._served_error):
                self.shutdown()
            try:
                c, _ = ls.accept()
            except socket.timeout:
                continue
            # one request per connection, then close: a connected client at dump time would be
            # an external unix peer, which CRIU refuses
            try:
                c.settimeout(5)
                buf = b""
                while not buf.endswith(b"\n"):
                    b = c.recv(65536)
                    if not b:
                        break
                    buf += b
                req = json.loads(buf or b"{}")
                if err:
                    resp = {"error": err}
                    self._served_error = True
                else:
                    resp = self.handle(req)
                c.sendall(json.dumps(resp).encode() + b"\n")
            except Exception as e:
                try:
                    c.sendall(json.dumps({"error": str(e)}).encode() + b"\n")
                except OSError:
                    pass
            finally:
                c.close()

    _served_error = False


def root_main(blob: str) -> None:
    import ctypes
    ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
    meta = json.loads(base64.b64decode(blob))
    os.chdir("/")
    fd = os.open("/dev/null", os.O_RDWR)
    for i in (0, 1, 2):
        os.dup2(fd, i)
    signal.signal(signal.SIGTERM, lambda *a: threading.Thread(target=sup.shutdown).start())
    sup = Supervisor(meta)
    sup.serve()


# ---------------------------------------------------------------- client side

def ctl_call(path: str, req: dict, timeout: float = 10) -> dict:
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(path)
        s.sendall(json.dumps(req).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            b = s.recv(1 << 20)
            if not b:
                break
            buf += b
        return json.loads(buf)
    finally:
        s.close()


def priv_cmd(*args: str) -> list[str]:
    """Re-run this file as root (sudo -n), with the session env knobs carried across."""
    keep = [f"{k}={v}" for k, v in os.environ.items()
            if k in ("SEETHIS_NS_PREFIX", "SEETHIS_SESSION_SUBNET", "SEETHIS_SESSION_DIR", "SEETHIS_PULSE_ROOT")]
    pre = [] if os.geteuid() == 0 else ["sudo", "-n"]
    return [*pre, "env", *keep, sys.executable, "-I", HERE, *args]


def viewers(m: dict) -> int:
    """How many VNC clients are connected to a GUI session (any client: our viewer, vncviewer, an
    `ssh -L` forward). Counted as connected unix sockets named with its VNC path. The accepted end of a
    unix connection is created in the CONNECTING socket's network namespace, so a viewer on the host
    shows up in the host's table, not the session's; both are read."""
    seen = set()
    for src in ("/proc/self/net/unix", f"/proc/{m['pid']}/net/unix"):
        try:
            rows = open(src).read().splitlines()[1:]
        except OSError:
            continue
        for r in rows:
            f = r.split()
            if len(f) >= 8 and f[7] == m["vnc"] and f[5] == "03":
                seen.add(f[6])
    return len(seen)


def _view_state(m: dict) -> str:
    if not m.get("gui"):
        return "no display"
    n = viewers(m)
    return "no viewer" if n == 0 else f"{n} viewer" + ("s" if n > 1 else "")


def start(cmd: list[str], gui: bool = False, name: str | None = None, env: dict | None = None,
          geometry: str = "1280x800", dbus: bool = False, audio: bool = False, wm: bool = True,
          audio_sink: str | None = None) -> dict:
    """Start CMD in a new movable session. Returns the meta record (id, pid, ns_ip, vnc, ...).
    Callable as any user with passwordless sudo; the tree runs as that user."""
    import pwd
    uid = int(os.environ.get("SUDO_UID", os.getuid())) if os.geteuid() == 0 else os.getuid()
    pw = pwd.getpwuid(uid)
    spec = {"cmd": cmd, "gui": gui, "name": name, "env": env or {}, "geometry": geometry, "dbus": dbus, "audio": audio, "wm": wm, "audio_sink": audio_sink,
            "uid": uid, "gid": pw.pw_gid, "user": pw.pw_name, "home": pw.pw_dir, "cwd": os.getcwd()}
    r = subprocess.run(priv_cmd("_start", json.dumps(spec)), capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"start failed rc={r.returncode}")
    return json.loads(r.stdout)


def live_root(m: dict) -> int | None:
    """Host pid of the session's supervisor (_root), found by the session's netns rather than trusted from
    meta: a rollback that restores the tree locally (kill + criu restore) gives it new pids, and nothing
    on that path rewrites meta (session 80c4a3 ran for hours while meta named a dead pid, so stop/find/view
    said "no live session"). The outermost _root in the netns is it; None if the netns holds none."""
    if alive(m.get("pid")):
        return m["pid"]
    ino = netns_inode(f"/run/netns/{m.get('netns')}") if m.get("netns") else None
    if not ino:
        return None
    roots = {}
    for p in procs_in_netns(ino):
        try:
            argv = open(f"/proc/{p}/cmdline", "rb").read().split(b"\0")
            with open(f"/proc/{p}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError):
            continue
        if b"_root" in argv and any(a.endswith(b"session.py") for a in argv) and alive(p):
            roots[p] = ppid
    top = [p for p, pp in roots.items() if pp not in roots]
    return top[0] if len(top) == 1 else None


def live_sessions() -> list[dict]:
    """Records of the sessions running here, each with pid set to where its supervisor is now."""
    out = []
    for m in all_meta():
        pid = live_root(m)
        if pid:
            m["pid"] = pid  # a rollback may have moved it; relocate() stores it
            out.append(m)
    return out


def find(ref: str | None) -> dict:
    """A live session by id, name or pid; the only one if ref is None."""
    live = live_sessions()
    if ref is None:
        if len(live) == 1:
            return live[0]
        raise LookupError("no session running" if not live else
                          "several sessions: " + ", ".join(f"{m['id']} ({m['name']})" for m in live))
    for m in live:
        if ref in (m["id"], m["name"], str(m["pid"])):
            return m
    raise LookupError(f"no live session {ref!r}")


def exec_in(ref: str | None, argv: list[str], env: dict | None = None, cwd: str | None = None) -> int:
    """Start argv inside a running session (forked by its supervisor). Returns the new pid."""
    m = find(ref)
    r = ctl_call(os.path.join(m["run_dir"], "ctl"), {"op": "exec", "argv": argv, "env": env or {}, "cwd": cwd})
    if "error" in r:
        raise RuntimeError(r["error"])
    return host_pid(m, r["pid"])


def host_pid(m: dict, pid: int) -> int:
    """The supervisor reports pids as it sees them. After a restore the session lives in its own pid
    namespace, so that is e.g. 17, and /proc/17 here is an unrelated process: a caller waiting for it to
    exit waits forever (gctl waited out its 10 s timeout on every helper). Map it to this machine's pid
    via NSpid, among processes in the session's pid namespace. Unchanged when there is no such namespace."""
    try:
        ns = os.readlink(f"/proc/{m['pid']}/ns/pid")
        if ns == os.readlink("/proc/self/ns/pid"):
            return pid
    except OSError:
        return pid
    for _ in range(50):  # the child may not have exec'd yet; it appears within milliseconds
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open(f"/proc/{d}/status") as f:
                    nspid = next((l.split()[1:] for l in f if l.startswith("NSpid:")), None)
                if nspid and len(nspid) > 1 and int(nspid[-1]) == pid and os.readlink(f"/proc/{d}/ns/pid") == ns:
                    return int(d)
            except (OSError, ValueError):
                continue
        time.sleep(0.01)
    raise RuntimeError(f"pid {pid} of session {m['id']} not found in its pid namespace")


def stop(ref: str | None, wait: float = 10) -> bool:
    """End the session and remove its plumbing before returning (netns, helper, record). The helper would
    do that too, but only ~10 s after the netns empties: a test checking `seethis gc` right after stop
    then saw a half-alive session (record naming the dead root, processes still exiting).
    Returns False if the tree had not gone within wait s; the helper then cleans up when it does."""
    m = find(ref)
    ctl_call(os.path.join(m["run_dir"], "ctl"), {"op": "stop"})
    ino = netns_inode(f"/run/netns/{m['netns']}") if m.get("netns") else None
    t0 = time.time()
    while time.time() - t0 < wait:
        if not live_root(m) and not (ino and procs_in_netns(ino)):
            _priv_or_local("_mark", m["id"], "gone")
            return True
        time.sleep(0.1)
    return False


def logs(ref: str | None, tail: int = RING) -> str:
    m = find(ref)
    return ctl_call(os.path.join(m["run_dir"], "ctl"), {"op": "log", "tail": tail}).get("log", "")


# ---------------------------------------------------------------- beam provider

def _app(rec: dict):
    """The adapter module for a session started by an app launcher (env SEETHIS_APP=chrome ->
    seethis.adapters.chrome). It may define session_target_meta(rec, meta), session_pre_dump(meta)
    and session_verify(meta, pid); a missing adapter just means no app hooks."""
    name = (rec.get("env") or {}).get("SEETHIS_APP")
    if not name or not name.isidentifier():
        return None
    try:
        import importlib
        return importlib.import_module(f"seethis.adapters.{name}")
    except ImportError:
        return None


def _target(m: dict):
    from seethis.beam.target import Target
    pids = tree_pids(m["pid"])
    bad = gpu_fds(pids) if os.geteuid() == 0 else []
    rss = 0
    for p in pids:
        try:
            for line in open(f"/proc/{p}/status"):
                if line.startswith("VmRSS:"):
                    rss += int(line.split()[1])
        except OSError:
            pass
    shown = " ".join(m["cmd"])[:60]
    detail = f"{'GUI ' if m['gui'] else ''}session {m['id']}: {shown} ({len(pids)} procs, {rss // 1024} MB)"
    meta = {k: m[k] for k in ("id", "k", "netns", "started", "cwd", "ns_ip", "host_ip", "name", "cmd", "gui", "display",
                              "geometry", "dbus", "user", "home", "run_dir", "vnc", "env")}
    meta["audio"], meta["pulse_root"] = m.get("audio", False), m.get("pulse_root")
    meta["pids"] = pids
    meta["netns_path"] = f"/run/netns/{m['netns']}"  # criu dump runs inside it, so the netns is not dumped
    # created by prepare_restore (as root); the mover must not try to create them as the user
    meta["provider_dirs"] = [sess_dir(m["id"])]
    meta["src_host"] = socket.gethostname()
    # a failed move thaws the stopped tree on A: a local criu restore would not recreate the
    # session's mount namespace (private /tmp)
    meta["rollback"] = "thaw"
    app = _app(m)
    if app and hasattr(app, "session_target_meta"):
        app.session_target_meta(m, meta)
    if app and hasattr(app, "session_verify"):
        # the app check talks to the running program (Chrome: every tab answers), so B restores it
        # running and pauses it again before answering A, instead of leaving it stopped until the commit
        meta["verify_live"] = True
    return Target(
        kind="session", id=f"session:{m['id']}", title=f"{m['name']} (seethis session)",
        detail=detail, movable=not bad,
        why_not=(f"a GPU device is open in the session ({', '.join(bad[:3])}); it cannot be frozen"
                 if bad else ""),
        root_pid=m["pid"],
        # --file-locks/--ghost-limit: Chrome profile locks and its unlinked 4 MB metrics file
        # --skip-in-flight: a half-accepted connection on a listening socket (VNC, DevTools)
        criu_dump_args=["--tcp-established", "--file-locks", "--ghost-limit", "64M", "--skip-in-flight"],
        # --tcp-established: connections inside the session (lo, its own address) restore intact.
        # Connections that leave it cannot continue from B's public address; post_restore resets
        # them at once (ss -K) so apps reconnect now instead of waiting on a silent far end.
        criu_restore_args=["--tcp-established", "--file-locks"],
        meta=meta)


class SessionProvider:
    kind = "session"
    criu = True

    def discover(self) -> list:
        return [_target(m) for m in live_sessions()]

    def pre_dump(self, t) -> None:
        # a viewer on A would only show "connection closed" once the session is gone
        if t.meta.get("gui"):
            from seethis import viewer
            t.meta["viewer_was_open"] = bool(viewer.close_viewers(t.meta["vnc"]))
            # `seethis send --no-view` (or SEETHIS_NO_VIEW=1): B does not open a window
            t.meta["view"] = os.environ.get("SEETHIS_NO_VIEW") != "1"  # SEETHIS_NO_VIEWER stays local to its machine
        app = _app(t.meta)
        if app and hasattr(app, "session_pre_dump"):
            app.session_pre_dump(t.meta)  # may add to t.meta (sent to B)
        # hold A's plumbing while the move is in flight (helper waits for this marker)
        _priv_or_local("_mark", t.meta["id"], "set")
        # the directory skeleton of the run dir: apps bind unix sockets in there (Chrome's
        # SingletonSocket in TMPDIR), and criu needs the directories to exist on B
        t.meta["run_tree"] = run_tree(t.meta["run_dir"])

    def prepare_restore(self, meta: dict) -> dict:
        r = subprocess.run(priv_cmd("_prepare", json.dumps(meta)), capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"session prepare_restore: {r.stderr.strip()}")
        return {"netns": f"/run/netns/{meta['netns']}", **mount_spec(meta)}

    def restore_mounts(self, meta: dict) -> dict:
        """A, for a rollback that restores locally: the same mounts B's restore gets."""
        return mount_spec(meta)

    def post_restore(self, meta: dict, pid: int) -> None:
        r = subprocess.run(priv_cmd("_restored", json.dumps(meta), str(pid)), capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"session post_restore: {r.stderr.strip()}")

    def post_commit(self, meta: dict, pid: int, app: bool = True) -> dict:
        """B, after A committed and the restored tree was resumed, before B acknowledges the commit (A
        waits for this, so it counts as frozen time): open the viewer (starts a process, returns at once).
        Returns what A may show the user: {"view": kind} or {"view_hint": text}, {"app": report}.
        app=False leaves the app's own check (Chrome's: ~2.1 s, it waits 2 s before checking tabs) to
        post_commit_late, which a mover that knows it calls after the ack; an older mover calls this one
        alone, so it still runs here. Never raises: the move is committed, and nothing here may fail it."""
        res: dict = {}
        if meta.get("gui") and meta.get("view", True) and os.environ.get("SEETHIS_NO_VIEWER") != "1":
            try:
                from seethis import viewer
                status = os.path.join(meta["run_dir"], "viewer.mapped")  # the viewer stamps it once mapped
                try:
                    os.unlink(status)
                except OSError:
                    pass
                r = viewer.open_on_desktop(meta, status)
                if "hint" in r:
                    res["view_hint"] = r["hint"]
                    print(r["hint"], file=sys.stderr)
                else:
                    res["view"] = r["kind"]
                    print(f"seethis: showing {meta['name']} on {r['kind']}", file=sys.stderr)
            except Exception as e:  # a missing viewer must not fail the move
                res["view_hint"] = f"seethis: could not open a viewer: {e}"
                print(res["view_hint"], file=sys.stderr)

        if app:
            res.update(self.post_commit_late(meta, pid))
        return res

    def post_commit_late(self, meta: dict, pid: int) -> dict:
        """B, after the commit is acknowledged: the app's own check on the live program (Chrome: every
        tab answers, a dead one is reopened). Not frozen time. Returns {"app": report}; never raises."""
        res: dict = {}
        app = _app(meta)
        if app and hasattr(app, "session_post_commit"):
            try:
                rep = app.session_post_commit(meta, pid)
                res["app"] = rep
                print(f"seethis: {meta.get('app') or 'app'} after resume: {json.dumps(rep)}", file=sys.stderr)
            except Exception as e:  # the move is committed; report, never fail it here
                res["app"] = {"error": str(e)}
                print(f"seethis: {meta.get('app') or 'app'} check after resume failed: {e}", file=sys.stderr)
        return res

    def verify_restore(self, meta: dict, pid: int) -> None:
        """B, after post_restore: an app adapter checks the app itself (Chrome: every tab answers,
        hung tabs are reopened with their state). Raising makes core kill this copy and retry."""
        app = _app(meta)
        if app and hasattr(app, "session_verify"):
            rep = app.session_verify(meta, pid)
            print(f"seethis: {meta.get('app') or 'app'} after restore: {json.dumps(rep)}", file=sys.stderr)

    def abort(self, t) -> None:
        """A, the move failed and the rollback put the tree back: by thaw (same pids) or by a local criu
        restore (new pids). Store where the supervisor is now and clear the moving marker."""
        _priv_or_local("_relocate", t.meta["id"])

    def post_send(self, t) -> None:
        """A, after B confirmed: drop A's netns and record now instead of waiting for the helper."""
        _priv_or_local("_mark", t.meta["id"], "gone")

    def failed_restore(self, meta: dict) -> None:
        """B, if the restore failed: remove what prepare_restore made."""
        subprocess.run(priv_cmd("_teardown", meta["id"]), capture_output=True)


def _priv_or_local(*args: str) -> None:
    subprocess.run(priv_cmd(*args), capture_output=True)


def priv_prepare(meta: dict) -> None:
    """Root, on B (or on A for core's `seethis restore-kept` after a failed rollback): same address, same
    netns name, DNS helper, run dir. Leftovers of the same session are replaced once nothing runs there."""
    sid, k = meta["id"], meta["k"]
    ns, veth = meta["netns"], veth_for(meta["netns"])
    old = read_meta(sid)
    if old and live_root(old):  # by netns: after a local rollback the record may name a dead pid
        raise RuntimeError(f"session {sid} is already running here")
    # leftovers of this same session (e.g. it lived here before and moved away): remove them,
    # but only if nothing runs in that netns any more
    ino = netns_inode(f"/run/netns/{ns}")
    if ino and procs_in_netns(ino):
        raise RuntimeError(f"netns {ns} exists here and has processes in it")
    net_down(sid, ns, veth)
    # keep sess_dir/run: the mover may already have placed carried files in it
    for f in ("meta.json", "moving", "helper.log"):
        try:
            os.unlink(os.path.join(sess_dir(sid), f))
        except OSError:
            pass
    if k in used_slots():
        raise RuntimeError(f"address {meta['ns_ip']} is in use here by another session")
    rec = dict(meta)
    rec.pop("pids", None)
    rec.update(veth=veth, pid=None, helper_pid=None)
    write_meta(rec)  # names() now resolve to A's names
    try:
        net_up(sid, k)
    except Exception:
        subprocess.run(["rm", "-rf", "--one-file-system", sess_dir(sid)])
        raise
    rd = meta["run_dir"]
    import pwd
    pw = pwd.getpwnam(meta["user"])
    os.makedirs(sess_dir(sid), exist_ok=True)
    os.chmod(sess_dir(sid), 0o755)
    for rel, mode in [("", 0o700), ("tmp", 0o700)] + [tuple(x) for x in meta.get("run_tree", [])]:
        p = os.path.join(rd, rel) if rel else rd
        if not os.path.isdir(p):
            os.makedirs(p, exist_ok=True)
            os.chown(p, pw.pw_uid, pw.pw_gid)
            os.chmod(p, mode)
        elif os.stat(p).st_uid == 0:  # made by root on the way (e.g. by makedirs above)
            os.chown(p, pw.pw_uid, pw.pw_gid)
    rec = dict(meta)
    rec.pop("pids", None)
    rec.update(uid=pw.pw_uid, gid=pw.pw_gid, pid=None, host=socket.gethostname(),
               started=meta.get("started") or time.time(), veth=veth)
    write_meta(rec)
    _mark(sid, "set")  # the helper must not reap the empty netns before criu restores into it
    rec["helper_pid"] = start_helper(sid)
    write_meta(rec)


def reset_outside_tcp(netns: str, ns_ip: str) -> int:
    """Root: abort every TCP connection in the session whose far end is outside it (the internet,
    the host side of the veth). Loopback and connections to the session's own address stay."""
    flt = ["(", "not", "dst", "127.0.0.0/8", "and", "not", "dst", ns_ip, "and", "not", "dst", "[::1]", ")"]
    base = ["nsenter", f"--net=/run/netns/{netns}", "ss", "-Htn", "state", "connected"]
    before = sh(*base, *flt, check=False).stdout.strip()
    sh("nsenter", f"--net=/run/netns/{netns}", "ss", "-K", "-Htn", "state", "connected", *flt, check=False)
    return len(before.splitlines()) if before else 0


def priv_restored(meta: dict, pid: int) -> None:
    rec = read_meta(meta["id"]) or dict(meta)
    rec["pid"] = pid
    rec["restored_at"] = time.time()
    if "--tcp-close" not in (meta.get("restore_args") or []):
        rec["reset_on_restore"] = reset_outside_tcp(rec["netns"], rec["ns_ip"])
    write_meta(rec)
    _mark(meta["id"], "clear")


def relocate(sid: str) -> int | None:
    """Root: point meta at the live supervisor (see live_root) and clear the moving marker."""
    m = read_meta(sid)
    if not m:
        return None
    pid = live_root(m)
    if pid and pid != m.get("pid"):
        m["pid"] = pid
        m["relocated_at"] = time.time()
        write_meta(m)
    _mark(sid, "clear")
    return pid


def _mark(sid: str, how: str) -> None:
    mk = os.path.join(sess_dir(sid), "moving")
    if how == "set":
        if os.path.isdir(sess_dir(sid)):
            open(mk, "w").close()
    elif how == "clear":
        try:
            os.unlink(mk)
        except OSError:
            pass
    elif how == "gone":
        m = read_meta(sid)
        if m and live_root(m):
            return  # still running here: not ours to remove, and its helper stays
        if m and m.get("helper_pid") and is_helper(m["helper_pid"], sid):
            try:
                os.kill(m["helper_pid"], signal.SIGTERM)
            except OSError:
                pass
        teardown(sid)


# ---------------------------------------------------------------- CLI

def _fmt_age(t: float) -> str:
    s = int(time.time() - t)
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def cli(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="seethis")
    sp = ap.add_subparsers(dest="verb", required=True)
    r = sp.add_parser("run", help="start CMD inside a new movable session")
    r.add_argument("--gui", action="store_true", help="give it its own X server (Xvnc)")
    r.add_argument("--name")
    r.add_argument("--geometry", default="1280x800")
    r.add_argument("--dbus", action="store_true", help="private D-Bus session bus inside the session")
    r.add_argument("--no-wm", action="store_true", help="no window manager: windows keep their own size and place")
    r.add_argument("--audio", action="store_true", help="in-session PulseAudio tunnelled to this machine's audio")
    r.add_argument("--audio-sink", metavar="NAME", help="with --audio: play to this sink of the machine instead of its default (tests use a null sink)")
    r.add_argument("--env", action="append", default=[], metavar="K=V")
    r.add_argument("--view", action="store_true", help="open a viewer right away")
    r.add_argument("--json", action="store_true")
    r.add_argument("cmd", nargs=argparse.REMAINDER)
    v = sp.add_parser("view", help="open a VNC viewer on a GUI session here")
    v.add_argument("ref", nargs="?")
    v.add_argument("--print", action="store_true", help="only print the VNC address")
    v.add_argument("--shot", metavar="PNG", help="save a screenshot instead (over VNC)")
    s = sp.add_parser("sessions", help="sessions on this machine")
    s.add_argument("--json", action="store_true")
    e = sp.add_parser("exec", help="start CMD inside a running session")
    e.add_argument("ref")
    e.add_argument("cmd", nargs=argparse.REMAINDER)
    k = sp.add_parser("stop", help="stop a session (kills its processes)")
    k.add_argument("ref", nargs="?")
    lg = sp.add_parser("logs", help="output of a session's processes")
    lg.add_argument("ref", nargs="?")
    a = ap.parse_args(argv)
    try:
        if a.verb == "run":
            cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
            if not cmd:
                ap.error("run: missing CMD")
            env = dict(x.split("=", 1) for x in a.env)
            m = start(cmd, gui=a.gui, name=a.name, env=env, geometry=a.geometry, dbus=a.dbus, audio=a.audio, wm=not a.no_wm,
                      audio_sink=a.audio_sink)
            if a.json:
                print(json.dumps(m))
            else:
                print(f"session {m['id']} ({m['name']}) pid {m['pid']}, address {m['ns_ip']}"
                      + (f", VNC {m['vnc']} (seethis view {m['id']})" if m["gui"] else ""))
            if a.view and m["gui"]:
                from seethis import viewer
                viewer.view(m)
            return 0
        if a.verb == "view":
            from seethis import viewer
            m = find(a.ref)
            if not m["gui"]:
                print(f"seethis: session {m['id']} has no display", file=sys.stderr)
                return 1
            if a.print:
                print(m["vnc"])
                return 0
            if a.shot:
                w, h = viewer.screenshot_png(m["vnc"], a.shot)
                print(f"{a.shot}: {w}x{h}")
                return 0
            return viewer.view(m)
        if a.verb == "sessions":
            ms = live_sessions()
            if a.json:
                print(json.dumps(ms))
                return 0
            if not ms:
                print("no sessions")
            for m in ms:
                print(f"{m['id']}  {m['name']:<16} pid {m['pid']:<8} {m['ns_ip']:<15} "
                      f"{_view_state(m):<12} up {_fmt_age(m['started'])}  "
                      + " ".join(m["cmd"])[:50])
            return 0
        if a.verb == "exec":
            cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
            print(exec_in(a.ref, cmd))
            return 0
        if a.verb == "stop":
            if not stop(a.ref):
                print("seethis: the session is still exiting; its helper removes the rest once it has", file=sys.stderr)
            return 0
        if a.verb == "logs":
            sys.stdout.write(logs(a.ref))
            return 0
    except (LookupError, RuntimeError, OSError) as ex:
        print(f"seethis: {ex}", file=sys.stderr)
        return 1
    return 2


def main() -> None:
    args = sys.argv[1:]
    if args and args[0].startswith("_"):
        op, rest = args[0], args[1:]
        if op == "_root":
            root_main(rest[0])
        elif op == "_helper":
            helper_main(rest[0])
        elif op == "_start":
            print(json.dumps(priv_start(json.loads(rest[0]))))
        elif op == "_prepare":
            priv_prepare(json.loads(rest[0]))
        elif op == "_restored":
            priv_restored(json.loads(rest[0]), int(rest[1]))
        elif op == "_relocate":
            print(json.dumps({"pid": relocate(rest[0])}))
        elif op == "_mark":
            _mark(rest[0], rest[1])
        elif op == "_teardown":
            teardown(rest[0])
        elif op == "_sweep":
            print(json.dumps(sweep_orphans(rest[0] == "dry")))
        else:
            sys.exit(f"unknown internal op {op}")
        return
    src = os.path.dirname(os.path.dirname(HERE))
    if src not in sys.path:
        sys.path.insert(0, src)
    sys.exit(cli(args))


if __name__ == "__main__":
    main()
