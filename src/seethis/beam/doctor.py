"""`seethis doctor HOST`: can a move from here to HOST work, and if not, what to run.

Each check is {"name", "ok", "detail", "fix"}; ok None means a warning (works, but worse). The same
local_checks() run here (A) and, over the link, on B (op "doctor"), so both sides answer the same
questions. Nothing here changes either machine.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess

from . import version


def _run(cmd: list[str], timeout: int = 20) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def chk(name: str, ok, detail: str = "", fix: str = "") -> dict:
    return {"name": name, "ok": ok, "detail": detail, "fix": fix}


def meminfo() -> dict:
    out = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":", 1)
        out[k] = int(v.split()[0]) * 1024
    return out


def local_checks(role: str) -> list[dict]:
    """role "A" (sender) or "B" (receiver): B also needs room for the image and, for GUI sessions, a viewer."""
    host = os.uname().nodename
    c = []
    sudo = _run(["sudo", "-n", "true"]).returncode == 0
    c.append(chk("passwordless sudo", sudo, "" if sudo else "sudo -n asks for a password",
                 "" if sudo else f"on {host}: allow sudo without a password for this user (CRIU runs as root)"))
    criu = shutil.which("criu") or ("/usr/sbin/criu" if os.path.exists("/usr/sbin/criu") else "")
    if not criu:
        c.append(chk("criu", False, "not installed", f"on {host}: ownbox update seethis --yes (installs criu)"))
    else:
        ver = _run([criu, "--version"]).stdout.split("\n")[0].replace("Version: ", "")
        if sudo:
            r = _run(["sudo", "-n", criu, "check"], timeout=60)
            ok = r.returncode == 0
            c.append(chk("criu check", ok, f"criu {ver}" + ("" if ok else ": " + (r.stderr or r.stdout).strip()[-200:]),
                         "" if ok else f"on {host}: sudo criu check (the kernel lacks something CRIU needs)"))
        else:
            c.append(chk("criu check", None, f"criu {ver}; not run (needs passwordless sudo)"))
    # rootops.adopt_orphan_sessions needs crit: without it a double-forked daemon with its own session
    # (Chrome's crashpad) is restored outside the tree, and the next move of it refuses
    crit = shutil.which("crit") or ("/usr/bin/crit" if os.path.exists("/usr/bin/crit") else "")
    crit_ok = bool(crit) and _run([crit, "-h"]).returncode == 0
    c.append(chk("crit (CRIU image tool)", True if crit_ok else None,
                 "works" if crit_ok else ("installed but fails to start (python-protobuf?)" if crit else "not installed")
                 + ("" if crit_ok else ": daemons that started their own session (Chrome's crashpad) come back outside "
                                       "the moved tree, so that program cannot move a second time"),
                 "" if crit_ok else f"on {host}: ownbox update seethis --yes (crit ships with criu on Arch)"))
    if sudo:
        try:
            from .mover import lock_sweep
            lk = lock_sweep(dry_run=True)
            c.append(chk("stale CRIU lock rules", True if lk.get("ok") and not lk.get("stale") else None,
                         f"{lk.get('stale')} iptables DROP rules left by old dumps (each drops a future connection "
                         f"that reuses its address/port pair)" if lk.get("ok") else lk.get("error", ""),
                         f"on {host}: seethis gc" if lk.get("stale") else ""))
        except Exception as e:
            c.append(chk("stale CRIU lock rules", None, f"not checked: {e}"))
    c.append(chk("kernel", True, os.uname().release))
    m = meminfo()
    avail = m.get("MemAvailable", 0)
    c.append(chk("free memory", avail > 1 << 30 if role == "B" else True, f"{avail / 2**30:.1f} GiB available",
                 "" if avail > 1 << 30 or role == "A" else f"on {host}: free memory; a restored program needs its whole RAM"))
    st = os.statvfs("/dev/shm")
    shm = st.f_bavail * st.f_frsize
    c.append(chk("room for images (/dev/shm)", shm > 512 << 20, f"{shm / 2**30:.1f} GiB free",
                 "" if shm > 512 << 20 else f"on {host}: free space in /dev/shm (images and the pre-stage store live there)"))
    if role == "B":
        xvnc = shutil.which("Xvnc")
        c.append(chk("Xvnc (GUI sessions)", True if xvnc else None, xvnc or "missing: GUI sessions cannot arrive here",
                     "" if xvnc else f"on {host}: ownbox update seethis --yes (tigervnc)"))
        gv = _run(["/usr/bin/python3", "-c", "import gi; gi.require_version('GtkVnc', '2.0')"]).returncode == 0
        c.append(chk("gtk-vnc viewer (GUI sessions)", True if gv else None,
                     "ok" if gv else "missing: a GUI session arrives but no window opens (seethis view works)",
                     "" if gv else f"on {host}: install gtk-vnc and python-gobject (ownbox asks; it is optional)"))
    c.append(chk("seethis version", True, f"protocol {version.PROTO}, commit {version.commit()}"))
    return c


def ssh_probe(host: str) -> dict:
    """Key login only (BatchMode): the move cannot type a password."""
    from .remote import ssh_base
    r = _run(ssh_base(host) + ["true"], timeout=30)
    if r.returncode == 0:
        return chk("ssh key login", True, f"ssh {host} works without a password")
    err = r.stderr.strip()
    if re.search(r"Permission denied", err):
        return chk("ssh key login", False, err[-160:], f"ssh-copy-id {host}   (then rerun: seethis doctor {host})")
    if re.search(r"REMOTE HOST IDENTIFICATION HAS CHANGED|Host key verification failed", err):
        return chk("ssh key login", False, "the host key changed", f"check it is really {host}, then: ssh-keygen -R {host}")
    return chk("ssh key login", False, f"cannot reach {host}: {err.splitlines()[-1] if err else 'no answer'}",
               f"is {host} on and on this network? try: ping {host}")


def render(checks: list[dict], where: str) -> list[str]:
    out = []
    for c in checks:
        tag = {True: "ok  ", False: "FAIL", None: "warn"}[c["ok"]]
        line = f"  {tag} {where}: {c['name']}" + (f" - {c['detail']}" if c["detail"] else "")
        out.append(line)
        if c["fix"] and c["ok"] is not True:
            out.append(f"       run: {c['fix']}")
    return out
