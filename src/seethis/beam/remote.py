"""Control over ssh, data over a direct TCP connection (or through ssh when
direct TCP cannot be made).

A runs `ssh HOST <find seethis> receive --stdio`. The first line A writes is a
JSON hello carrying a fresh 32-byte key; B answers with a JSON line naming a
TCP port it listens on and the address A reached it at (from SSH_CONNECTION).
A connects there; if that fails within a few seconds, A says {"tunnel": true}
and both sides run the same encrypted Link over the ssh pipes instead.
"""
from __future__ import annotations

import json
import os
import select
import shlex
import socket
import subprocess
import sys
import time

from .wire import Link, LinkError, tcp_link

OWNBOX_PATH = "$HOME/.local/share/ownbox/tools/seethis/bin/seethis"
CONNECT_TIMEOUT = float(os.environ.get("SEETHIS_CONNECT_TIMEOUT", "4"))


def log(msg: str) -> None:
    print(f"seethis: {msg}", file=sys.stderr, flush=True)


def ssh_base(host: str) -> list[str]:
    return ["ssh", "-T", "-o", "StrictHostKeyChecking=accept-new", "-o", "BatchMode=yes",
            "-o", "ServerAliveInterval=10", "-o", "ConnectTimeout=10", host]


def remote_seethis_cmd(args: str) -> str:
    """Shell snippet run on B: find seethis there and exec it with args."""
    override = os.environ.get("SEETHIS_REMOTE", "")
    # double quotes, not shlex: the override may say $HOME, which must expand on B
    cands = f'"{override}"' if override else ""
    script = (f'for c in {cands} "$(command -v seethis 2>/dev/null)" "{OWNBOX_PATH}"; do '
              f'[ -n "$c" ] && [ -x "$c" ] && exec "$c" {args}; done; '
              'echo "seethis is not installed on $(uname -n) (tried PATH and ~/.local/share/ownbox/tools/seethis)" >&2; exit 127')
    return "sh -c " + shlex.quote(script)


def host_known(host: str) -> bool:
    name = _ssh_g(host).get("hostname", host)
    r = subprocess.run(["ssh-keygen", "-F", name], capture_output=True)
    return r.returncode == 0


def _ssh_g(host: str) -> dict:
    try:
        out = subprocess.run(["ssh", "-G", host], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return {}
    d = {}
    for line in out.splitlines():
        k, _, v = line.partition(" ")
        d.setdefault(k, v)
    return d


def fingerprint(host: str) -> str:
    name = _ssh_g(host).get("hostname", host)
    r = subprocess.run(["ssh-keygen", "-lF", name], capture_output=True, text=True)
    return " ".join(l.split(None, 2)[-1] for l in r.stdout.splitlines() if not l.startswith("#"))[:200]


class Remote:
    """A's handle on B: the ssh process plus the Link."""

    def __init__(self, host: str, args: str = "receive --stdio"):
        self.host = host
        known = host_known(host)
        self.key = os.urandom(32)
        self.p = subprocess.Popen(ssh_base(host) + [remote_seethis_cmd(args)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=sys.stderr, bufsize=0)
        self._line({"hello": 1, "key": self.key.hex(), "from": os.uname().nodename})
        info = self._read_line(timeout=30)
        if not known:
            log(f"new host {host}: key accepted and remembered ({fingerprint(host) or 'fingerprint unavailable'})")
        self.info = info
        self.link = self._connect(info)

    def _line(self, obj) -> None:
        self.p.stdin.write((json.dumps(obj) + "\n").encode())
        self.p.stdin.flush()

    def _read_line(self, timeout: float) -> dict:
        end, buf = time.time() + timeout, b""
        fd = self.p.stdout.fileno()
        while not buf.endswith(b"\n"):
            r, _, _ = select.select([fd], [], [], max(0.0, end - time.time()))
            if not r:
                raise LinkError(f"no answer from seethis on {self.host} within {timeout:.0f} s")
            d = os.read(fd, 1)
            if not d:
                rc = self.p.wait(timeout=5)
                raise LinkError(f"ssh to {self.host} ended (exit {rc}) before seethis answered; see the message above")
            buf += d
        return json.loads(buf)

    def _connect(self, info: dict) -> Link:
        addr, port = info.get("addr"), info.get("port")
        if addr and port and not os.environ.get("SEETHIS_FORCE_TUNNEL"):
            try:
                s = socket.create_connection((addr, port), timeout=CONNECT_TIMEOUT)
                s.settimeout(None)
                link = tcp_link(s, self.key, "A")
                link.send_json({"hello": "tcp"})
                self._line({"tunnel": False})
                return link
            except OSError as e:
                log(f"direct TCP to {addr}:{port} failed ({e}); tunneling the data through ssh")
        self._line({"tunnel": True})
        return Link(self.p.stdout, self.p.stdin, self.key, "A", kind="ssh")

    def close(self) -> None:
        self.link.close()
        try:
            self.p.stdin.close()
        except Exception:
            pass
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()


def serve_stdio() -> tuple[Link, dict]:
    """B side of the handshake. Returns the Link and A's hello."""
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    hello = json.loads(_readline_raw(stdin.fileno()))
    key = bytes.fromhex(hello["key"])
    conn = os.environ.get("SSH_CONNECTION", "").split()
    addr = conn[2] if len(conn) >= 4 else None
    ls = None
    lo, hi = _port_range()
    for port in (range(lo, hi + 1) if lo else [0]):
        try:
            ls = socket.create_server(("::" if addr and ":" in addr else "0.0.0.0", port))
            break
        except OSError:
            continue
    info = {"addr": addr, "port": ls.getsockname()[1] if ls else None, "host": os.uname().nodename,
            "kernel": os.uname().release}
    stdout.write((json.dumps(info) + "\n").encode())
    stdout.flush()
    ans = json.loads(_readline_raw(stdin.fileno()))
    if not ans.get("tunnel") and ls:
        ls.settimeout(CONNECT_TIMEOUT + 5)
        c, _ = ls.accept()
        ls.close()
        link = tcp_link(c, key, "B")
        link.recv_json()
    else:
        if ls:
            ls.close()
        link = Link(stdin, stdout, key, "B", kind="ssh")
    return link, hello


def _port_range() -> tuple[int, int]:
    r = os.environ.get("SEETHIS_BEAM_PORTS", "")
    if "-" in r:
        a, b = r.split("-")
        return int(a), int(b)
    return 0, 0


def _readline_raw(fd: int) -> bytes:
    """Byte by byte, so nothing after the newline is swallowed by a buffer
    (in tunnel mode the binary link follows on the same pipe)."""
    buf = b""
    while not buf.endswith(b"\n"):
        d = os.read(fd, 1)
        if not d:
            raise LinkError("control channel closed")
        buf += d
    return buf
