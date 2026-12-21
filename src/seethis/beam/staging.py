"""File parity between A and B: hash what the tree maps, ship what differs.

A's hashes are cached by (size, mtime, inode) in ~/.cache/seethis/hashes.json,
so a second move of the same program does not re-read a 200 MB Chrome binary.
"""
from __future__ import annotations

import hashlib
import json
import os

CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "seethis", "hashes.json")


def _load() -> dict:
    try:
        return json.load(open(CACHE))
    except Exception:
        return {}


def _save(c: dict) -> None:
    try:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        tmp = CACHE + f".{os.getpid()}"
        json.dump(c, open(tmp, "w"))
        os.replace(tmp, CACHE)
    except OSError:
        pass


def sha256(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return None


def hash_files(paths, fsroot: str = "") -> dict[str, str]:
    """fsroot: read the files through /proc/PID/root (a tree in another mount ns)."""
    cache, out, dirty = _load(), {}, False
    for p in sorted(set(paths)):
        try:
            st = os.stat(fsroot + p)
        except OSError:
            continue
        sig = [st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev]
        c = cache.get(p)
        if c and c[:4] == sig:
            out[p] = c[4]
            continue
        h = sha256(fsroot + p)
        if h:
            out[p] = h
            cache[p] = sig + [h]
            dirty = True
    if dirty:
        _save(cache)
    return out


def compare(hashes: dict[str, str]) -> list[str]:
    """B side: which of A's files B does not have byte-identical at the same path."""
    return [p for p, h in hashes.items() if sha256(p) != h]


# ---- B's content-addressed store of staged files (tmpfs; survives across moves)
CAS = "/dev/shm/seethis-cas"


def cas_path(h: str) -> str:
    return os.path.join(CAS, h)


def cas_has(h: str) -> bool:
    return os.path.isfile(cas_path(h))


def cas_put(root: str, hashes: dict[str, str]) -> int:
    """Move received files from root/<path> into the store, verifying each hash."""
    os.makedirs(CAS, mode=0o755, exist_ok=True)
    n = 0
    for p, h in hashes.items():
        src = root + p
        if not os.path.isfile(src):
            continue
        got = sha256(src)
        if got != h:
            raise ValueError(f"staged {p} arrived with the wrong hash")
        os.replace(src, cas_path(h))
        n += 1
    return n
