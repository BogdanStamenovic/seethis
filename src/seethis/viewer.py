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
            if enc == -223:  # DesktopSize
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


def _viewer_argv(meta: dict) -> list[str]:
    exe = shutil.which("vncviewer")
    if not exe:
        raise RuntimeError("vncviewer not found (install tigervnc)")
    return [exe, "-Shared", meta["vnc"]]


def view(meta: dict) -> int:
    """Open a viewer from the current desktop environment (blocks until it is closed)."""
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        env = desktop_env(meta.get("user") or os.environ.get("USER", ""))
        if not env:
            print(f"seethis: no display here; the session's VNC socket is {meta['vnc']} "
                  f"(from another machine: ssh -L 5900:{meta['vnc']} THIS_HOST, then localhost:5900)",
                  file=sys.stderr)
            return 1
        os.environ.update(env)
    return subprocess.call(_viewer_argv(meta))


def desktop_env(user: str) -> dict | None:
    """DISPLAY/XAUTHORITY/WAYLAND_DISPLAY/XDG_RUNTIME_DIR of USER's running graphical session,
    read from gnome-shell (or any process that has DISPLAY) in /proc. Needs root or that user."""
    import pwd
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return None
    best = None
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            if os.stat(f"/proc/{p}").st_uid != uid:
                continue
            comm = open(f"/proc/{p}/comm").read().strip()
            env = dict(kv.split("=", 1) for kv in open(f"/proc/{p}/environ", "rb").read().decode(
                errors="replace").split("\0") if "=" in kv)
        except (OSError, ValueError):
            continue
        if "DISPLAY" in env and (comm == "gnome-shell" or best is None):
            best = {k: env[k] for k in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
                                        "DBUS_SESSION_BUS_ADDRESS") if k in env}
            if comm == "gnome-shell":
                break
    return best


def open_on_desktop(meta: dict) -> int | None:
    """After a restore on B: show the session on B's desktop, if B has one. Returns the viewer pid."""
    env = desktop_env(meta["user"])
    if not env:
        return None
    import pwd
    pw = pwd.getpwnam(meta["user"])
    argv = _viewer_argv(meta)
    if os.geteuid() == 0:
        argv = ["setpriv", f"--reuid={pw.pw_uid}", f"--regid={pw.pw_gid}", "--init-groups", *argv]
    full = {"PATH": "/usr/bin:/bin", "HOME": pw.pw_dir, "USER": meta["user"], **env}
    p = subprocess.Popen(argv, env=full, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    return p.pid


def close_viewers(vnc: str) -> list[int]:
    """Terminate this user's vncviewers that show the session at socket path VNC. They would only
    show an error after the move (B opens its own), and a client connected over the unix socket
    at dump time is an external peer that CRIU refuses."""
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
        if argv and os.path.basename(argv[0]) == b"vncviewer" and vnc.encode() in argv[1:]:
            try:
                os.kill(int(p), 15)
                out.append(int(p))
            except OSError:
                pass
    return out
