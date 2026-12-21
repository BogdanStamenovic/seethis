"""Who owns the program during a move: the handover protocol between A and B.

Exactly one copy of the program may run at any time, and a failure at any step must leave one copy
that can run. The steps, and what happens when the link dies at each (docs/BEAM-handover.md has the
measured table):

  A: freeze -> ship image (E frame) ----------------------------------> B: restore, record "awaiting",
                                                                            reply "restored" (it runs)
  A: record decision "commit" on disk, send "commit" -----------------> B: record "committed", reply
  A: kill its frozen copy, post_send, "done"

  * link dies before the image's end frame was sent: B cannot have restored. A thaws.
  * B reports a failed restore: B has nothing. A thaws (and may retry with a fresh dump).
  * link dies after the end frame, before A decided: A does not know whether B runs a copy. B, on a dead
    link while "awaiting", STOPS its copy ("pending") and waits for A. A asks B over a new ssh:
    `resolve MID abort` -> B kills its copy (or records the abort if its restore is still under way)
    -> A thaws.
  * link dies after A decided commit: A asks `resolve MID commit` -> B resumes (if pending) -> A kills.
  * B unreachable for the resolve: A keeps its copy FROZEN, never thaws on a guess, and says to run
    `seethis resolve HOST MID` later. Zero copies run until then, but one is intact and nothing forks.

B never resumes or kills a pending copy on its own: only A's decision does, and A writes it down before
sending "commit", so A never thaws once it may have committed.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import subprocess
import time

from . import proc

STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "seethis", "beam")


def log(msg: str) -> None:
    import sys
    print(f"seethis: {msg}", file=sys.stderr, flush=True)


def fault(name: str) -> bool:
    """Test fault injection: SEETHIS_FAULT is a comma list (e.g. a-drop-after-commit,resolve-unreachable)."""
    return name in os.environ.get("SEETHIS_FAULT", "").split(",")


# ---------------------------------------------------------------- records

def _path(name: str) -> str:
    return os.path.join(STATE, f"{name}.json")


@contextlib.contextmanager
def locked(mid: str):
    """B's record of a move is changed only under this lock: the receive loop and a resolve call from a
    new ssh session can run at the same time."""
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, f"{mid}.lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def read(name: str) -> dict | None:
    try:
        with open(_path(name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write(name: str, rec: dict) -> None:
    os.makedirs(STATE, exist_ok=True)
    tmp = _path(name) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rec, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _path(name))


# ---------------------------------------------------------------- B side

def tree(root: int) -> list[int]:
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        if os.path.exists(f"/proc/{p}"):
            out.append(p)
            todo += proc.children(p)
    return out


def _under(pid: int, init: int | None) -> bool:
    """pid descends from the move's pid ns init (no init recorded: the old non-pid-ns restore, trust it)."""
    if not init:
        return True
    p = pid
    for _ in range(64):
        if p == init:
            return True
        if p <= 1:
            return False
        p = proc.ppid(p)
    return False


def _signal(root: int, sig: int, init: int | None = None) -> None:
    if not _under(root, init):
        # never signal a stranger: a wrong pid once named an unrelated process on B (ttyjob, VM batch 2)
        log(f"not signalling {root}: it is not under this move's pid ns init {init}")
        return
    pids = tree(root)
    for p in (pids if sig != signal.SIGCONT else reversed(pids)):
        try:
            os.kill(p, sig)
        except ProcessLookupError:
            pass


def kill_copy(rec: dict) -> None:
    """B's restored copy: its unit, its root, and the pid ns init (killing that ends the whole ns)."""
    if rec.get("unit"):
        subprocess.run(["sudo", "-n", "systemctl", "kill", "-s", "KILL", rec["unit"]], capture_output=True)
    for p in (rec.get("pid"), rec.get("init")):
        if p:
            subprocess.run(["sudo", "-n", "kill", "-9", str(p)], capture_output=True)


def b_restored(mid: str, rec: dict) -> bool:
    """Record a fresh restore as awaiting A's decision. False (and the copy is killed) if A already gave
    the move up while the restore was still running."""
    with locked(mid):
        old = read(mid)
        if old and old.get("state") == "aborted":
            kill_copy(rec)
            return False
        write(mid, dict(rec, state="awaiting", at=time.time()))
        return True


def pause(root: int, init: int | None = None) -> None:
    _signal(root, signal.SIGSTOP, init)


def b_link_lost(mid: str, why: str = "") -> str:
    """The link died before A's decision arrived: stop our copy and wait for A (never resume or kill it
    on our own: A may already have thawed its copy, or may already have decided commit)."""
    with locked(mid):
        rec = read(mid)
        if rec and rec.get("state") == "awaiting":
            _signal(rec["pid"], signal.SIGSTOP, rec.get("init"))
            rec["state"] = "pending"
            write(mid, rec)
            log(f"{why or 'link to A lost before its decision'}: copy {rec['pid']} kept stopped; "
                f"A resolves it (seethis resolve on A), nothing here resumes or kills it")
        return rec.get("state") if rec else "none"


def b_resolve(mid: str, decision: str) -> dict:
    with locked(mid):
        rec = read(mid)
        if rec is None:
            if decision == "abort":
                # the image may still be arriving or restoring: make sure it never runs
                write(mid, {"id": mid, "state": "aborted", "at": time.time()})
                return {"state": "aborted", "had_copy": False}
            return {"state": "none"}
        st = rec.get("state")
        if st in ("awaiting", "pending"):
            if decision == "commit":
                _signal(rec["pid"], signal.SIGCONT, rec.get("init"))  # the copy is stopped while undecided
                rec["state"] = "committed"
            else:
                kill_copy(rec)
                rec["state"] = "aborted"
            write(mid, rec)
            return {"state": rec["state"], "had_copy": True, "was": st}
        return {"state": st, "had_copy": st == "committed"}


# ---------------------------------------------------------------- A side

def a_decide(mid: str, rec: dict) -> None:
    """Written (and fsynced) before "commit" leaves A: from here on A never thaws its copy."""
    write(f"out-{mid}", dict(rec, decision="commit", at=time.time()))


def a_record(mid: str, rec: dict, decision: str) -> None:
    write(f"out-{mid}", dict(rec, decision=decision, at=time.time()))


def ask_b(host: str, mid: str, decision: str, tries: int = 3) -> dict:
    """Out of band, over a new ssh session. Returns B's state, or {"state": "unreachable"}."""
    from .remote import remote_seethis_cmd, ssh_base
    if fault("resolve-unreachable"):
        host = "seethis-fault-unreachable.invalid"
    err = ""
    for i in range(tries):
        try:
            r = subprocess.run(ssh_base(host) + [remote_seethis_cmd(f"receive --resolve {mid} --decision {decision}")],
                               capture_output=True, text=True, timeout=60)
            for line in reversed(r.stdout.splitlines()):
                if line.startswith("{"):
                    return json.loads(line)
            err = (r.stderr or r.stdout).strip()[-300:]
        except (subprocess.TimeoutExpired, ValueError) as e:
            err = str(e)
        if i + 1 < tries:
            time.sleep(2)
    return {"state": "unreachable", "error": err}


def a_apply(rec: dict, b: dict) -> dict:
    """Act on B's answer for A's frozen copy. Returns {"owner": "B"|"A"|"unresolved", ...}."""
    from .mover import rootop_unlock
    pids = rec.get("pids", [])
    if b.get("state") == "committed":
        for p in reversed(pids):
            try:
                os.kill(p, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if rec.get("tcp"):
            rootop_unlock(rec["root"])
        return {"owner": "B", "how": "B runs it; A's frozen copy killed"}
    if b.get("state") in ("aborted", "none") and rec.get("decision") == "abort":
        if rec.get("tcp"):
            rootop_unlock(rec["root"])
        for p in pids:
            try:
                os.kill(p, signal.SIGCONT)
            except ProcessLookupError:
                pass
        alive = [p for p in pids if os.path.exists(f"/proc/{p}")]
        return {"owner": "A" if alive else "none", "how": "thaw" + (" + network unlock" if rec.get("tcp") else "")
                + ("" if alive else " (but A's copy is gone)")}
    return {"owner": "unresolved", "b": b,
            "how": f"A's copy is kept frozen; run: seethis resolve {rec.get('host')} {rec.get('id')}"}
