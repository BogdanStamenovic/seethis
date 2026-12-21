"""Viewing a GUI session: launch TigerVNC's vncviewer, or talk RFB directly (stdlib only).

The RFB client is small on purpose: it takes screenshots (raw encoding, 32 bpp) and sends key
and pointer events, which is what the tests need to check a session by program rather than by
eye. A session's VNC server listens only on a unix socket (RUN_DIR/vnc, mode 0600, in a 0700
directory of the user), so SecurityType None is safe: only the user can connect. From another
machine: ssh -L 5900:RUN_DIR/vnc HOST, then a VNC client on localhost:5900.
"""
from __future__ import annotations

import os
import shutil
import socket
import struct
import subprocess
import sys
import zlib


class RFB:
    def __init__(self, addr: str, port: int = 5900, timeout: float = 10, shared: bool = True):
        """addr: a unix socket path (a session's RUN_DIR/vnc) or a host name/address."""
        if addr.startswith("/"):
            self.s = socket.socket(socket.AF_UNIX)
            self.s.settimeout(timeout)
            self.s.connect(addr)
        else:
            self.s = socket.create_connection((addr, port), timeout=timeout)
        ver = self._n(12)
        if not ver.startswith(b"RFB "):
            raise OSError(f"not a VNC server: {ver!r}")
        self.s.sendall(b"RFB 003.008\n")
        n = self._n(1)[0]
        if n == 0:
            raise OSError("VNC server refused: " + self._n(struct.unpack(">I", self._n(4))[0]).decode())
        types = self._n(n)
        if 1 not in types:
            raise OSError(f"VNC server wants authentication (types {list(types)})")
        self.s.sendall(b"\x01")
        if struct.unpack(">I", self._n(4))[0] != 0:
            raise OSError("VNC security handshake failed")
        self.s.sendall(b"\x01" if shared else b"\x00")
        self.w, self.h = struct.unpack(">HH", self._n(4))
        self._n(16)  # server pixel format; we set our own below
        self.name = self._n(struct.unpack(">I", self._n(4))[0]).decode(errors="replace")
        # 32 bpp, depth 24, little endian, true colour, r<<16 g<<8 b
        self.s.sendall(struct.pack(">B3xBBBBHHHBBB3x", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        self.s.sendall(struct.pack(">BxHi", 2, 1, 0))  # SetEncodings: raw only

    def _n(self, n: int) -> bytes:
        b = bytearray()
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise OSError("VNC connection closed")
            b += c
        return bytes(b)

    def snapshot(self) -> bytes:
        """Full framebuffer as BGRX bytes, w*h*4."""
        self.s.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, self.w, self.h))
        fb = bytearray(self.w * self.h * 4)
        while True:
            t = self._n(1)[0]
            if t == 0:
                break
            if t == 1:  # colour map
                self._n(1); _, k = struct.unpack(">HH", self._n(4)); self._n(6 * k)
            elif t == 2:  # bell
                continue
            elif t == 3:  # cut text
                self._n(3); self._n(struct.unpack(">I", self._n(4))[0])
            else:
                raise OSError(f"unexpected VNC message {t}")
        self._n(1)
        nrect = struct.unpack(">H", self._n(2))[0]
        for _ in range(nrect):
            x, y, w, h, enc = struct.unpack(">HHHHi", self._n(12))
            if enc in (-223, -308):  # DesktopSize, ExtendedDesktopSize (after resize())
                if enc == -308:
                    n = self._n(4)[0]
                    self._n(16 * n)
                self.w, self.h = w, h
                fb = bytearray(w * h * 4)
                continue
            if enc != 0:
                raise OSError(f"unexpected encoding {enc}")
            data = self._n(w * h * 4)
            for row in range(h):
                o = ((y + row) * self.w + x) * 4
                fb[o:o + w * 4] = data[row * w * 4:(row + 1) * w * 4]
        return bytes(fb)

    def key(self, keysym: int, down: bool | None = None) -> None:
        if down is None:
            self.key(keysym, True)
            self.key(keysym, False)
            return
        self.s.sendall(struct.pack(">BBxxI", 4, 1 if down else 0, keysym))

    def type(self, text: str) -> None:
        for ch in text:
            self.key(0xFF0D if ch == "\n" else ord(ch))

    def click(self, x: int, y: int, button: int = 1) -> None:
        self.s.sendall(struct.pack(">BBHH", 5, 0, x, y))
        self.s.sendall(struct.pack(">BBHH", 5, 1 << (button - 1), x, y))
        self.s.sendall(struct.pack(">BBHH", 5, 0, x, y))

    def resize(self, w: int, h: int) -> None:
        """Ask the server to resize the display, as a viewer does when its window is resized
        (SetDesktopSize; Xvnc only accepts it from a client that announced ExtendedDesktopSize)."""
        self.s.sendall(struct.pack(">BxHii", 2, 2, 0, -308))
        self.s.sendall(struct.pack(">BxHHBx", 251, w, h, 1) + struct.pack(">IHHHHI", 0, 0, 0, w, h, 0))

    def close(self) -> None:
        self.s.close()


def png(path: str, w: int, h: int, bgrx: bytes) -> None:
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        row = bgrx[y * w * 4:(y + 1) * w * 4]
        for x in range(w):
            b, g, r = row[4 * x], row[4 * x + 1], row[4 * x + 2]
            raw += bytes((r, g, b))
    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def screenshot_png(addr: str, path: str, port: int = 5900) -> tuple[int, int]:
    c = RFB(addr, port)
    try:
        fb = c.snapshot()
        png(path, c.w, c.h, fb)
        return c.w, c.h
    finally:
        c.close()


# ---------------------------------------------------------------- the viewer window

GTK_VIEWER = r"""
import os, socket, sys, time
import gi
gi.require_version("Gtk", "3.0"); gi.require_version("GtkVnc", "2.0")
from gi.repository import Gtk, GtkVnc, GLib
GLib.set_prgname("seethis-view"); GLib.set_application_name("seethis")
sock_path, title, status = sys.argv[1], sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else "")
s = socket.socket(socket.AF_UNIX); s.connect(sock_path)
win = Gtk.Window(title=title); d = GtkVnc.Display()
d.set_scaling(False)
try:
    d.set_allow_resize(True)  # resizing the window resizes the session's display (SetDesktopSize)
except AttributeError:
    pass
state = {"mapped": False, "init": False, "done": False}
def report():
    if state["mapped"] and state["init"] and not state["done"] and status:
        state["done"] = True
        with open(status, "w") as f:
            f.write(f"{time.time():.3f} {d.get_width()}x{d.get_height()}\n")
def on_init(*_):
    win.resize(d.get_width(), d.get_height()); state["init"] = True; report()
def on_map(*_):
    state["mapped"] = True; report()
d.connect("vnc-initialized", on_init)
d.connect("vnc-disconnected", lambda *_: Gtk.main_quit())  # the session moved away or ended
win.connect("map-event", on_map); win.connect("destroy", Gtk.main_quit)
win.add(d); d.open_fd(s.fileno()); win.show_all(); Gtk.main()
"""


def _have_gtk_vnc() -> bool:
    r = subprocess.run(["/usr/bin/python3", "-c", "import gi; gi.require_version('GtkVnc', '2.0'); "
                        "gi.require_version('Gtk', '3.0'); from gi.repository import GtkVnc, Gtk"],
                       capture_output=True)
    return r.returncode == 0


def viewer_argv(meta: dict, env: dict, status: str = "") -> list[str]:
    """The viewer command for this desktop. gtk-vnc (GTK3, native Wayland and X11, reads the unix
    socket) first; TigerVNC's vncviewer needs an X server, so only where DISPLAY is set."""
    title = f"{meta['name']} (seethis {meta['id']})"
    if _have_gtk_vnc():
        return ["/usr/bin/python3", "-c", GTK_VIEWER, meta["vnc"], title] + ([status] if status else [])
    exe = shutil.which("vncviewer")
    if exe and env.get("DISPLAY"):
        return [exe, "-Shared", "-RemoteResize=1", f"-DesktopName={title}", meta["vnc"]]
    raise RuntimeError("no VNC viewer for this desktop: install gtk-vnc (python gi) or tigervnc with X")


def view(meta: dict) -> int:
    """Open a viewer from the current terminal's desktop, or the user's graphical session."""
    env = {k: v for k, v in os.environ.items()}
    if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
        found = desktop_env(meta.get("user") or os.environ.get("USER", ""))
        if not found:
            print(hint(meta), file=sys.stderr)
            return 1
        env.update(found["env"])
    rc = subprocess.call(viewer_argv(meta, env), env=env)
    # closing the window is a detach, not a quit
    print(f"seethis: {meta['name']} keeps running; `seethis view {meta['id']}` reopens it, "
          f"`seethis stop {meta['id']}` ends it", file=sys.stderr)
    return rc


def hint(meta: dict) -> str:
    return (f"seethis: no graphical session here. To see session {meta['id']}: from a machine with a "
            f"display, `ssh -L 5900:{meta['vnc']} {socket.gethostname()}` and a VNC client on "
            f"localhost:5900, or `seethis send` it to that machine.")


def _environ(pid: str) -> dict:
    return dict(kv.split("=", 1) for kv in open(f"/proc/{pid}/environ", "rb").read().decode(
        errors="replace").split("\0") if "=" in kv)


def _logind_graphical(user: str) -> list[str]:
    """Session ids of USER's active graphical logins (Type wayland or x11), seat sessions first."""
    r = subprocess.run(["loginctl", "list-sessions", "--no-legend"], capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        w = line.split()
        if len(w) >= 3 and w[2] == user:
            p = subprocess.run(["loginctl", "show-session", w[0], "-p", "Type", "-p", "Active", "-p", "Seat"],
                               capture_output=True, text=True).stdout
            kv = dict(x.split("=", 1) for x in p.split() if "=" in x)
            if kv.get("Type") in ("wayland", "x11") and kv.get("Active") == "yes":
                out.append((0 if kv.get("Seat") else 1, w[0]))
    return [sid for _, sid in sorted(out)]


def desktop_env(user: str) -> dict | None:
    """Where USER can see a window on this machine, and the environment to reach it:
    1. their active graphical login (logind session of type wayland/x11; env of its gnome-shell or
       any process of that session that has a display);
    2. else a use-computer virtual desktop (headless gnome-shell, Wayland only).
    Returns {"kind", "env"} or None. Needs root or that user."""
    import pwd
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return None
    keys = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
    procs = []
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            if os.stat(f"/proc/{p}").st_uid != uid:
                continue
            procs.append((p, open(f"/proc/{p}/comm").read().strip(),
                          open(f"/proc/{p}/cmdline", "rb").read().split(b"\0"), _environ(p)))
        except (OSError, ValueError):
            continue
    virtual = {argv[argv.index(b"--wayland-display") + 1].decode() for p, c, argv, e in procs
               if c == "gnome-shell" and b"--headless" in argv and b"--wayland-display" in argv}
    logins = _logind_graphical(user)
    for sid in logins:
        cands = [(c != "gnome-shell", p, e) for p, c, _, e in procs
                 if e.get("XDG_SESSION_ID") == sid and (e.get("WAYLAND_DISPLAY") or e.get("DISPLAY"))]
        if cands:
            _, p, e = sorted(cands)[0]
            return {"kind": f"login session {sid}", "env": {k: e[k] for k in keys if k in e}}
    if logins:
        # A systemd-managed GNOME (the laptop, GNOME 49) starts gnome-shell and the apps under the user
        # manager: they carry no XDG_SESSION_ID, and the processes that do (gdm-wayland-session,
        # gnome-session-init-worker) have no display. Take the display of a desktop process instead,
        # as long as its socket is live and it is not a use-computer virtual desktop.
        cands = []
        for p, c, _, e in procs:
            wd, rd = e.get("WAYLAND_DISPLAY"), e.get("XDG_RUNTIME_DIR", "")
            if not wd or wd in virtual or not e.get("XDG_CURRENT_DESKTOP"):
                continue
            if os.path.exists(wd if wd.startswith("/") else os.path.join(rd, wd)):
                cands.append((not e.get("DISPLAY"), int(p), e))
        if cands:
            _, p, e = sorted(cands)[0]
            return {"kind": f"login session {logins[0]}", "env": {k: e[k] for k in keys if k in e}}
    for p, c, argv, e in procs:
        if c == "gnome-shell" and b"--headless" in argv and b"--wayland-display" in argv:
            wd = argv[argv.index(b"--wayland-display") + 1].decode()
            env = {k: e[k] for k in keys if k in e}
            env["WAYLAND_DISPLAY"] = wd
            env.pop("DISPLAY", None)
            return {"kind": f"virtual desktop {wd}", "env": env}
    return None


def open_on_desktop(meta: dict, status: str = "") -> dict:
    """After a restore on B: show the session on B's desktop, detached and owned by the user.
    Returns {"pid", "kind"} or {"hint"} when B has no graphical session."""
    found = desktop_env(meta["user"])
    if not found:
        return {"hint": hint(meta)}
    import pwd
    pw = pwd.getpwnam(meta["user"])
    env = {"PATH": "/usr/bin:/bin", "HOME": pw.pw_dir, "USER": meta["user"], "LOGNAME": meta["user"],
           **found["env"]}
    if env.get("WAYLAND_DISPLAY"):
        env["GDK_BACKEND"] = "wayland"
    argv = viewer_argv(meta, env, status)
    if os.geteuid() == 0:
        argv = ["setpriv", f"--reuid={pw.pw_uid}", f"--regid={pw.pw_gid}", "--init-groups", *argv]
    p = subprocess.Popen(argv, env=env, cwd=pw.pw_dir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    return {"pid": p.pid, "kind": found["kind"]}


def close_viewers(vnc: str) -> list[int]:
    """Terminate viewers showing the session at socket path VNC (ours or vncviewer). They would only
    show an error after the move (B opens its own), and a client connected over the unix socket at
    dump time is an external peer that CRIU refuses."""
    me, out = os.getuid(), []
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            if os.stat(f"/proc/{p}").st_uid != me and me != 0:
                continue
            argv = open(f"/proc/{p}/cmdline", "rb").read().split(b"\0")
        except OSError:
            continue
        if vnc.encode() in argv[1:] and (os.path.basename(argv[0]) == b"vncviewer" or b"GtkVnc" in b" ".join(argv)):
            try:
                os.kill(int(p), 15)
                out.append(int(p))
            except OSError:
                pass
    return out
