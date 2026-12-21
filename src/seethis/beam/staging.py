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


def touch(h: str) -> None:
    """Mark a store entry used now (LRU order is mtime)."""
    try:
        os.utime(cas_path(h))
    except OSError:
        pass


def in_use() -> tuple[set[str], set[str]]:
    """(store hashes, overlay dirs) referenced by any mount namespace on this machine. A restored tree's
    mount ns shows its bind mounts in /proc/PID/mountinfo with the source path inside /dev/shm."""
    seen_ns, shas, ovl = set(), set(), set()
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            mns = os.readlink(f"/proc/{d}/ns/mnt")
        except OSError:
            continue
        if mns in seen_ns:
            continue
        try:
            txt = open(f"/proc/{d}/mountinfo").read()
        except OSError:
            continue
        seen_ns.add(mns)
        for line in txt.splitlines():
            f = line.split()
            if len(f) > 4 and "/seethis-cas/" in f[3]:
                shas.add(os.path.basename(f[3]))
            if "upperdir=" in line:
                for opt in line.rsplit(" ", 1)[-1].split(","):
                    if opt.startswith("upperdir=") and "/seethis-ovl-" in opt:
                        ovl.add(opt[9:].split("/seethis-ovl-")[1].split("/")[0])
    return shas, ovl


def store_status() -> dict:
    ents = []
    if os.path.isdir(CAS):
        for h in os.listdir(CAS):
            try:
                st = os.stat(cas_path(h))
                ents.append((st.st_mtime, st.st_size, h))
            except OSError:
                pass
    ovls = [d for d in os.listdir("/dev/shm") if d.startswith("seethis-ovl-")]
    return {"entries": len(ents), "bytes": sum(e[1] for e in ents), "overlays": len(ovls), "_ents": ents, "_ovls": ovls}


def gc(cap: int | None = None, dry_run: bool = False) -> dict:
    """Evict least recently used store entries until under cap (never one a live tree has mounted),
    and remove overlay dirs no mount references any more (root-owned: via sudo)."""
    if cap is None:
        cap = int(float(os.environ.get("SEETHIS_CAS_MAX_MB", "1024")) * 1024 * 1024)
    s = store_status()
    used, ovl_used = in_use()
    total, freed, evicted = s["bytes"], 0, 0
    for mtime, size, h in sorted(s["_ents"]):
        if total - freed <= cap:
            break
        if h in used:
            continue
        if not dry_run:
            try:
                os.unlink(cas_path(h))
            except OSError:
                continue
        freed += size
        evicted += 1
    stale_ovl = [d for d in s["_ovls"] if d[len("seethis-ovl-"):] not in ovl_used]
    if stale_ovl and not dry_run:
        import subprocess
        subprocess.run(["sudo", "-n", "rm", "-rf", "--one-file-system", *[f"/dev/shm/{d}" for d in stale_ovl]],
                       capture_output=True)
    return {"store_bytes_before": total, "store_bytes_after": total - freed, "evicted": evicted,
            "in_use": len(used), "cap_bytes": cap, "overlays_removed": len(stale_ovl), "dry_run": dry_run}
