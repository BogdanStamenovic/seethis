"""`tree`: any process tree of this user that no other provider claimed.

A candidate is a process-group leader owned by the user whose parent is not in
the same group (a job started from a shell, a nohup'd loop, a daemonized
script). Desktop plumbing, shells with a terminal and our own ancestors are
skipped. Every candidate is run through the blocker preflight; the ones that
cannot move are still listed, with the reason.
"""
from __future__ import annotations

import os

from . import proc
from .target import BaseProvider, Target

# never offered: the desktop, the session plumbing, terminals' own processes, agents' harnesses
SKIP_COMM = {
    "systemd", "(sd-pam)", "dbus-daemon", "dbus-broker", "dbus-broker-lau", "pipewire", "pipewire-pulse",
    "wireplumber", "gnome-shell", "gnome-session-b", "gnome-keyring-d", "Xwayland", "at-spi-bus-laun",
    "at-spi2-registr", "xdg-desktop-por", "xdg-document-po", "xdg-permission-", "gvfsd", "sshd", "sshd-session",
    "ssh-agent", "gpg-agent", "tmux: server", "tmux: client", "sudo", "login", "agetty", "fzf",
    "gnome-terminal-", "ptyxis", "kgx", "kitty", "alacritty", "foot", "konsole", "xterm", "wezterm-gui",
}
PARENTS = {"init", "systemd", "tmux: server", "sshd-session", "sshd", "sudo", "setsid", "nohup", "python3", "seethis"}
SHELLS = {"bash", "zsh", "fish", "sh", "dash"}


INTERPRETERS = ("python", "python3", "node", "bash", "sh", "zsh", "perl", "ruby", "deno", "bun")


def label(argv: list[str], comm: str) -> str:
    """A short name: the script for an interpreter (python3 x/counter.py -> counter), else the program."""
    name = comm
    if argv and os.path.basename(argv[0]).rstrip("0123456789.") in INTERPRETERS:
        script = next((a for a in argv[1:] if not a.startswith("-")), "")
        if script:
            name = os.path.splitext(os.path.basename(script))[0]
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:32] or "prog"


class TreeProvider(BaseProvider):
    kind = "tree"
    criu = True

    def __init__(self) -> None:
        self.claimed: set[int] = set()

    def set_claimed(self, pids: set[int]) -> None:
        self.claimed = pids

    def discover(self) -> list[Target]:
        me = os.getpid()
        mine = {me, *proc.ancestors(me)}
        here = os.getcwd()
        near_cwd = here if here not in ("/", os.path.expanduser("~")) else None
        my_tty = proc.tty_nr(me)
        out = []
        for pid in proc.all_pids():
            if proc.owner(pid) != proc.UID or pid in self.claimed or pid in mine:
                continue
            c = proc.comm(pid)
            if not c or c in SKIP_COMM or c.startswith(("gsd-", "gvfs", "evolution-", "tracker-", "gnome-", "xdg-")):
                continue
            pgid, sid = proc.pgid_sid(pid)
            if pgid != pid:
                continue
            par = proc.ppid(pid)
            if par and proc.pgid_sid(par)[0] == pgid:
                continue
            # a tree root hangs off init, the user's systemd, a shell, tmux or sshd; a child that some
            # other program forked (a postgres backend, a browser helper) is part of that program
            pc = proc.comm(par) if par > 1 else "init"
            if not (par <= 1 or pc in PARENTS or pc in SHELLS or proc.owner(par) != proc.UID):
                continue
            if c in SHELLS and proc.tty_nr(pid) and sid == pid:
                continue  # an interactive login shell: its terminal stays here (use `seethis term`)
            pids = proc.tree(pid)
            if mine & set(pids) or self.claimed & set(pids):
                continue
            t = self.target_for(pid, pids)
            c = proc.cwd(pid)
            # "near" = plausibly what the caller means: started under the caller's cwd or on its terminal.
            # The bare picker shows only these, so a stray Enter cannot move someone else's database.
            t.meta["near"] = bool((near_cwd and (c == near_cwd or c.startswith(near_cwd + "/")))
                                  or (my_tty and proc.tty_nr(pid) == my_tty))
            out.append(t)
        out.sort(key=lambda t: (not t.movable, -t.root_pid))
        return out

    def target_for(self, pid: int, pids: list[int] | None = None) -> Target:
        ti = proc.inspect(pid, pids)
        argv = proc.cmdline(pid)
        dump = ["--tcp-established", "--file-locks", "--ghost-limit", "64M"]
        restore = ["--tcp-close", "--file-locks"]
        why = ""
        if ti.shell_job:
            dump.append("--shell-job")
            restore.append("--shell-job")
        meta_extra: dict = {}
        if ti.ext_tty and ti.shell_job:
            # a job started in a terminal here: on B it gets a new terminal under a term holder
            name = f"{label(argv, proc.comm(pid))}-{proc.ns_pid(pid)}"  # the pid it sees itself as: same across moves
            sockdir = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "seethis-term")
            meta_extra = {"adopt_tty": os.path.join(sockdir, name + ".sock"),
                          "hint": f"it has a new terminal there: seethis term attach {name}"}
        elif ti.ext_tty:
            why = "it writes to a terminal on this machine that it does not control (start it under `seethis term`, or with output to a file)"
        blockers = ti.blockers + ([why] if why else [])
        title = " ".join(argv)[:80] or proc.comm(pid)
        detail = f"pid {pid}, {len(ti.pids)} process(es), {ti.rss_kb // 1024} MB RSS, cwd {proc.cwd(pid)}"
        if ti.warnings:
            detail += "; " + "; ".join(ti.warnings)
        return Target(kind="tree", id=f"tree:{pid}", title=title, detail=detail, movable=not blockers,
                      why_not="; ".join(blockers), root_pid=pid, criu_dump_args=dump, criu_restore_args=restore,
                      meta={"pids": ti.pids, "argv": argv, **meta_extra})
