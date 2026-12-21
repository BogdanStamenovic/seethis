"""`term`: a shell under a seethis term holder (src/seethis/term.py).

The holder owns the pty master, so CRIU moves holder + shell + whatever runs
in it as one tree; on B you reattach with `seethis term attach NAME`. A
client attached on A is dropped just before the dump (it is a unix peer
outside the tree).
"""
from __future__ import annotations

import os

from .. import term
from . import proc
from .target import BaseProvider, Target


def holders() -> list[tuple[int, str]]:
    out = []
    for pid in proc.all_pids():
        if proc.owner(pid) != proc.UID:
            continue
        a = proc.cmdline(pid)
        if len(a) >= 5 and a[1] == "-I" and a[2].endswith("/term.py") and a[3] == "holder" and "--adopt-fd" not in a:
            # (an --adopt-fd holder only keeps the terminal of a program moved here; the program itself is a tree)
            out.append((pid, a[4]))
    return out


class TermProvider(BaseProvider):
    kind = "term"
    criu = True

    def discover(self) -> list[Target]:
        out = []
        for pid, sock in holders():
            pids = proc.tree(pid)
            ti = proc.inspect(pid, pids)
            # an attached client is fine: pre_dump drops it
            blockers = [b for b in ti.blockers if sock not in b]
            name = os.path.basename(sock)[:-5] if sock.endswith(".sock") else sock
            kids = [proc.comm(p) for p in pids[1:]]
            fg = " > ".join(kids) or "(empty)"
            shell = pids[1] if len(pids) > 1 else pid
            detail = f"{fg}; cwd {proc.cwd(pids[-1])}; {len(pids)} processes, {ti.rss_kb // 1024} MB"
            if ti.warnings:
                detail += "; " + "; ".join(ti.warnings)
            out.append(Target(kind="term", id=f"term:{name}", title=f"terminal {name}: {fg}", detail=detail,
                              movable=not blockers, why_not="; ".join(blockers), root_pid=pid,
                              criu_dump_args=["--tcp-established", "--file-locks", "--ghost-limit", "64M"],
                              criu_restore_args=["--tcp-close", "--file-locks"],
                              meta={"pids": pids, "sock": sock, "name": name, "shell_pid": shell,
                                    "hint": f"attach there with: seethis term attach {name}"}))
        return out

    def pre_dump(self, t: Target) -> None:
        try:
            term.freeze(t.meta["sock"])
        except OSError:
            pass  # nobody attached and the socket is busy: the preflight will say if a client remains
