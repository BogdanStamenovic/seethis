# beam.py plus zstd: tar in RAM -> zstd -3 -> ChaCha20-Poly1305 -> TCP, and back. Chrome's CRIU image is
# ~280 MB raw but ~42 MB after zstd -3 (measured), which matters on a metered link.
# send KEY SRC HOST PORT | recv KEY DST PORT
import io, os, socket, struct, subprocess, sys, tarfile, time
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
mode, keyf = sys.argv[1], sys.argv[2]
aead = ChaCha20Poly1305(open(keyf, "rb").read())
if mode == "send":
    src, host, port = sys.argv[3], sys.argv[4], int(sys.argv[5])
    t0 = time.time(); buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t: t.add(src, arcname=".")
    raw = buf.getvalue(); z = subprocess.run(["zstd", "-3", "-T0", "-c"], input=raw, capture_output=True, check=True).stdout
    nonce = os.urandom(12); ct = aead.encrypt(nonce, z, None); t1 = time.time()
    with socket.create_connection((host, port), timeout=10) as s:
        s.settimeout(600); s.sendall(struct.pack("!Q", len(ct)) + nonce + ct)
        s.shutdown(socket.SHUT_WR); s.recv(1)  # wait for the receiver's ack: "sent" means extracted on B
    print(f"sent {len(raw)} raw, {len(ct)} on wire; pack {t1-t0:.3f} s, wire+unpack {time.time()-t1:.3f} s")
else:
    dst, port = sys.argv[3], int(sys.argv[4])
    ls = socket.socket(); ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(("0.0.0.0", port)); ls.listen(1)
    open(dst + ".ready", "w").close()
    c, _ = ls.accept(); f = c.makefile("rb")
    n = struct.unpack("!Q", f.read(8))[0]; nonce = f.read(12); ct = f.read(n)
    z = aead.decrypt(nonce, ct, None)
    raw = subprocess.run(["zstd", "-d", "-c"], input=z, capture_output=True, check=True).stdout
    os.makedirs(dst, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw)) as t: t.extractall(dst, filter="fully_trusted")
    c.sendall(b"k"); c.close()
    print(f"received {len(ct)} on wire, {len(raw)} raw, into {dst}")
