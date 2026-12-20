# Copy of ../beam.py with zlib before encryption (spike 4). Kept separate so parallel spikes using beam.py are not disturbed.
# Encrypted, memory-only transfer of a CRIU image dir. send: tar in RAM -> ChaCha20-Poly1305 -> TCP.
# recv: TCP -> decrypt -> extract into a tmpfs dir. Key is a 32-byte file (pairing comes later).
import io, os, socket, struct, sys, tarfile
import zlib  # stdlib in every Python; CRIU page images (mostly heap) shrink ~5x (spike venv is 3.13: no compression.zstd)
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
mode, keyf = sys.argv[1], sys.argv[2]
aead = ChaCha20Poly1305(open(keyf, "rb").read())
if mode == "send":
    src, host, port = sys.argv[3], sys.argv[4], int(sys.argv[5])
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t: t.add(src, arcname=".")
    nonce = os.urandom(12); ct = aead.encrypt(nonce, zlib.compress(buf.getvalue(), 1), None)
    with socket.create_connection((host, port), timeout=10) as s:
        s.settimeout(300)  # 10 s was too short for ~14 MB over a Tailscale DERP relay
        s.sendall(struct.pack("!Q", len(ct)) + nonce + ct)
    print(f"sent {len(buf.getvalue())} bytes plaintext, {len(ct)} encrypted")
else:
    dst, port = sys.argv[3], int(sys.argv[4])
    ls = socket.socket(); ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(("0.0.0.0", port)); ls.listen(1)
    open(dst + ".ready", "w").close()
    c, _ = ls.accept(); f = c.makefile("rb")
    n = struct.unpack("!Q", f.read(8))[0]; nonce = f.read(12); ct = f.read(n)
    pt = zlib.decompress(aead.decrypt(nonce, ct, None))
    os.makedirs(dst, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(pt)) as t: t.extractall(dst, filter="fully_trusted")
    print(f"received {len(pt)} bytes, decrypted into {dst}")
