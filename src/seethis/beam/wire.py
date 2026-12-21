"""Encrypted, framed, streamed link between A and B.

Every frame: 4-byte big-endian length of the ciphertext, then
ChaCha20-Poly1305(type byte + payload). The nonce is never sent: it is a
4-byte direction tag plus a 64-bit counter, so a replayed, dropped or
reordered frame fails authentication. One fresh key per move, handed over
inside the ssh control channel.

Directories are streamed: tar ("w|", no seeking) -> zstd -> 256 KiB frames,
so an image never has to sit in RAM twice. The receiver acks with the byte
counts once the tree is extracted, and send_dir waits for that ack.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import tarfile
import time
from compression import zstd

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

CHUNK = 256 * 1024
MAX_FRAME = 4 * 1024 * 1024


class LinkError(Exception):
    pass


class Link:
    """role is "A" (sender of the move) or "B"; each side encrypts with its own direction tag."""

    def __init__(self, rfile, wfile, key: bytes, role: str, sock: socket.socket | None = None, kind: str = "tcp"):
        self.r, self.w, self.sock, self.kind = rfile, wfile, sock, kind
        self.aead = ChaCha20Poly1305(key)
        self.tx_tag = b"A->B" if role == "A" else b"B->A"
        self.rx_tag = b"B->A" if role == "A" else b"A->B"
        self.tx_n = self.rx_n = 0
        self.bytes_out = self.bytes_in = 0
        self.end_attempted = False
        # seconds spent per stage of a directory stream, to tell the link from our own CPU (see send_dir)
        self.tm = {"encrypt": 0.0, "write": 0.0, "read": 0.0, "decrypt": 0.0, "compress": 0.0, "decompress": 0.0}

    # ---- frames
    def send(self, typ: bytes, payload: bytes = b"") -> None:
        nonce = self.tx_tag + struct.pack("!Q", self.tx_n)
        self.tx_n += 1
        t0 = time.perf_counter()
        ct = self.aead.encrypt(nonce, typ + payload, None)
        t1 = time.perf_counter()
        self.w.write(struct.pack("!I", len(ct)) + ct)
        t2 = time.perf_counter()
        self.tm["encrypt"] += t1 - t0
        self.tm["write"] += t2 - t1
        self.bytes_out += 4 + len(ct)
        if typ != b"D":
            self.w.flush()

    def flush(self) -> None:
        t0 = time.perf_counter()
        self.w.flush()
        self.tm["write"] += time.perf_counter() - t0

    def _read(self, n: int) -> bytes:
        b = bytearray()
        while len(b) < n:
            d = self.r.read(n - len(b))
            if not d:
                raise LinkError("link closed by peer")
            b += d
        return bytes(b)

    def recv(self) -> tuple[bytes, bytes]:
        t0 = time.perf_counter()
        (n,) = struct.unpack("!I", self._read(4))
        if n > MAX_FRAME + 64:
            raise LinkError(f"frame too large ({n})")
        ct = self._read(n)
        nonce = self.rx_tag + struct.pack("!Q", self.rx_n)
        self.rx_n += 1
        t1 = time.perf_counter()
        try:
            pt = self.aead.decrypt(nonce, ct, None)
        except Exception:
            raise LinkError("frame failed authentication (wrong key, tampering or lost frame)") from None
        self.tm["read"] += t1 - t0
        self.tm["decrypt"] += time.perf_counter() - t1
        self.bytes_in += 4 + n
        return pt[:1], pt[1:]

    # ---- json
    def send_json(self, obj) -> None:
        self.send(b"J", json.dumps(obj).encode())

    def recv_json(self, expect_type: bytes = b"J"):
        t, p = self.recv()
        if t == b"X":
            raise LinkError("peer failed: " + p.decode(errors="replace"))
        if t != expect_type:
            raise LinkError(f"protocol: expected {expect_type!r} frame, got {t!r}")
        return json.loads(p)

    def send_error(self, msg: str) -> None:
        try:
            self.send(b"X", msg.encode())
        except Exception:
            pass

    # ---- directory streams
    def send_dir(self, entries: list[tuple[str, str]], level: int = 3, exclude: set[str] | None = None) -> dict:
        """entries: (local path, name in the archive). exclude: glob patterns matched against each
        member's basename (e.g. "Cache"), whole subtrees skipped. Returns stats incl. the peer's ack."""
        t0 = time.time()
        tm0 = dict(self.tm)
        w = _FrameWriter(self, level)
        flt = None
        if exclude:
            import fnmatch

            def flt(ti):
                base = os.path.basename(ti.name)
                return None if any(fnmatch.fnmatch(base, pat) for pat in exclude) else ti
        with tarfile.open(fileobj=w, mode="w|", format=tarfile.PAX_FORMAT) as tf:
            for src, arc in entries:
                tf.add(src, arcname=arc, recursive=True, filter=flt)
        w.close()
        # from here the receiver may have the whole stream: a sender that loses the link now cannot know
        # whether the peer acted on it (the mover's handover then asks out of band)
        self.end_attempted = True
        self.send(b"E", json.dumps({"raw": w.raw, "wire": w.wire}).encode())
        t_end = time.time()
        ack = self.recv_json(b"A")
        parts = {k: round(self.tm[k] - tm0[k], 3) for k in ("compress", "encrypt", "write")}
        # write = blocked on the socket (link or a slow receiver); tar = reading files + tarfile itself
        parts["tar"] = round(t_end - t0 - sum(parts.values()), 3)
        parts["ack_wait"] = round(time.time() - t_end, 3)
        return {"raw": w.raw, "wire": w.wire, "seconds": round(time.time() - t0, 3), "ack": ack, "parts": parts}

    def recv_dir(self, dst: str) -> dict:
        t0 = time.time()
        tm0 = dict(self.tm)
        os.makedirs(dst, exist_ok=True)
        rd = _FrameReader(self)
        with tarfile.open(fileobj=rd, mode="r|") as tf:
            tf.extractall(dst, filter="fully_trusted")
        rd.drain()
        parts = {k: round(self.tm[k] - tm0[k], 3) for k in ("read", "decrypt", "decompress")}
        # read = waiting on the socket (the link or a slow sender); extract = tarfile + writing files
        parts["extract"] = round(time.time() - t0 - sum(parts.values()), 3)
        st = {"raw": rd.raw, "wire": rd.wire, "seconds": round(time.time() - t0, 3), "parts": parts}
        self.send(b"A", json.dumps(st).encode())
        return st

    def close(self) -> None:
        for f in (self.w, self.r):
            try:
                f.close()
            except Exception:
                pass
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass


class _FrameWriter:
    """File-like sink: compress, then emit D frames of up to CHUNK bytes."""

    def __init__(self, link: Link, level: int):
        self.link, self.c = link, zstd.ZstdCompressor(level=level)
        self.buf = bytearray()
        self.raw = self.wire = 0

    def write(self, data) -> int:
        self.raw += len(data)
        t0 = time.perf_counter()
        self.buf += self.c.compress(bytes(data))
        self.link.tm["compress"] += time.perf_counter() - t0
        while len(self.buf) >= CHUNK:
            self._emit(bytes(self.buf[:CHUNK]))
            del self.buf[:CHUNK]
        return len(data)

    def _emit(self, b: bytes) -> None:
        self.wire += len(b)
        self.link.send(b"D", b)

    def close(self) -> None:
        self.buf += self.c.flush()
        while self.buf:
            self._emit(bytes(self.buf[:CHUNK]))
            del self.buf[:CHUNK]
        self.link.flush()

    def flush(self) -> None:
        pass


class _FrameReader:
    """File-like source for tarfile "r|": pulls D frames, decompresses, stops at E."""

    def __init__(self, link: Link):
        self.link, self.d = link, zstd.ZstdDecompressor()
        self.buf = bytearray()
        self.done = False
        self.raw = self.wire = 0
        self.trailer: dict = {}

    def _pull(self) -> None:
        t, p = self.link.recv()
        if t == b"D":
            self.wire += len(p)
            t0 = time.perf_counter()
            out = self.d.decompress(p)
            self.link.tm["decompress"] += time.perf_counter() - t0
            self.raw += len(out)
            self.buf += out
        elif t == b"E":
            self.done = True
            self.trailer = json.loads(p)
        elif t == b"X":
            raise LinkError("peer failed mid-stream: " + p.decode(errors="replace"))
        else:
            raise LinkError(f"protocol: unexpected {t!r} frame in a directory stream")

    def read(self, n: int = -1) -> bytes:
        while not self.done and (n < 0 or len(self.buf) < n):
            self._pull()
        if n < 0:
            n = len(self.buf)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def drain(self) -> None:
        """tarfile stops at the end-of-archive blocks; consume the rest up to E."""
        while not self.done:
            self._pull()
        self.buf.clear()


def tcp_link(sock: socket.socket, key: bytes, role: str) -> Link:
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return Link(sock.makefile("rb", buffering=1 << 20), sock.makefile("wb", buffering=1 << 20), key, role, sock, "tcp")
