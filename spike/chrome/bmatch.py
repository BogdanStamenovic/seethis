# B side of the file-parity check. stdin: "sha256  path" lines from A. argv: prefix maps "A_PREFIX=B_PREFIX".
# Prints one line per file: "ok PATH" (B has it identical), "map PATH BPATH" (identical file elsewhere on B,
# e.g. the same Chrome build installed under /opt), or "need PATH" (A must ship it).
import hashlib, os, sys
maps = [a.split("=", 1) for a in sys.argv[1:]]
def h(p):
    try:
        with open(p, "rb") as f: return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError: return None
for line in sys.stdin:
    want, path = line.split(None, 1); path = path.strip()
    if h(path) == want: print("ok", path); continue
    for a, b in maps:
        if path.startswith(a) and h(b + path[len(a):]) == want:
            print("map", path, b + path[len(a):]); break
    else: print("need", path)
