"""The parts that need root, run as `sudo -n PY -m seethis.beam.rootops VERB SPEC.json`.

  restore SPEC   private mount ns -> A's differing files bound over B's
                 (or overlaid where B has no such file) -> optional hidden
                 paths, private devpts, netns -> criu restore -d in its own
                 systemd scope. Prints {"pid": N} on success.
  dump SPEC      criu dump --leave-stopped, then hand the image to the user.

Kept stdlib-only and small: everything else runs as the user.
"""
from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import sys
import time

CRIU_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin"


def sh(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"{' '.join(cmd)}: {r.stderr.strip() or r.stdout.strip()}")


def log_errors(log: str, n: int = 12) -> str:
    try:
        lines = open(log, errors="replace").read().splitlines()
    except OSError:
        return "(no criu log)"
    errs = [l for l in lines if "Error" in l or "rror (" in l or "fail" in l.lower()]
    return "\n".join((errs or lines)[-n:])


def overlay_dirs(files: list[list[str]]) -> tuple[list[tuple[str, str]], dict[str, list[tuple[str, str]]]]:
    """Split staged (src, dst) files into binds (B has a file at dst) and overlays:
    nearest existing ancestor dir -> files below it that B lacks."""
    binds, over = [], {}
    for src, dst in files:
        if os.path.isfile(dst):
            binds.append((src, dst))
        else:
            anc = os.path.dirname(dst)
            while not os.path.isdir(anc):
                anc = os.path.dirname(anc)
            over.setdefault(anc, []).append((src, dst))
    # an overlay on a parent hides later overlays' work below it only if nested; merge nested into the top-most
    tops: dict[str, list[str]] = {}
    for anc in sorted(over, key=len):
        top = next((t for t in tops if anc == t or anc.startswith(t.rstrip("/") + "/")), None)
        tops.setdefault(top or anc, []).extend(over[anc])
    return binds, tops


def _mkdir_owned(d: str, uid: int, gid: int = -1) -> None:
    """mkdir -p; directories this creates belong to the user (the restored tree binds sockets in them)."""
    missing = []
    p = d
    while p and p != "/" and not os.path.exists(p):
        missing.append(p)
        p = os.path.dirname(p)
    for m in reversed(missing):
        os.mkdir(m, 0o700 if m.startswith("/run/") or "/tmp/" in m else 0o755)
        os.chown(m, uid, gid)


def read_pstree(path: str) -> list[dict]:
    """pid/ppid/pgid/sid of each pstree.img entry: 8 bytes of magic, then (u32 LE length, PstreeEntry
    protobuf) records with fields 1 pid, 2 ppid, 3 pgid, 4 sid (varints), 5 threads (ignored)."""
    b = open(path, "rb").read()
    out, i = [], 8
    while i < len(b):
        if i + 4 > len(b):
            raise ValueError("truncated pstree.img")
        n = int.from_bytes(b[i:i + 4], "little")
        i += 4
        e, j, end = {"pid": 0, "ppid": 0, "pgid": 0, "sid": 0}, i, i + n
        while j < end:
            key, j = _varint(b, j)
            f, wt = key >> 3, key & 7
            if wt == 0:
                v, j = _varint(b, j)
                if f in (1, 2, 3, 4):
                    e[("pid", "ppid", "pgid", "sid")[f - 1]] = v
            elif wt == 2:
                ln, j = _varint(b, j)
                j += ln
            else:
                raise ValueError(f"unexpected wire type {wt} in pstree.img")
        out.append(e)
        i = end
    return out


def _varint(b: bytes, i: int) -> tuple[int, int]:
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7f) << s
        if c < 0x80:
            return v, i
        s += 7


def _orphans(ents: list[dict]) -> bool:
    """Would adopt_orphan_sessions change anything: a session or process group whose leader is not in
    the image, other than the root's own (a shell job's lives outside the tree on purpose)."""
    pids = {e["pid"] for e in ents}
    root = next((e for e in ents if not e.get("ppid")), ents[0]) if ents else None
    if not root:
        return False
    return bool(({e["sid"] for e in ents} - pids - {root["sid"]}) or ({e["pgid"] for e in ents} - pids - {root["pgid"]}))


def adopt_orphan_sessions(img: str) -> int:
    """Give every session whose leader is not in the image a new leader from inside it. Returns how many.

    Chrome's crashpad handler (any daemon that double-forks with setsid in between) has a session whose
    leader exited long ago. CRIU restores such a task under a temporary helper that plays the leader and
    then exits; the task is orphaned at that moment, before CRIU has given the tree's root back its
    PR_SET_CHILD_SUBREAPER, so it is adopted by the pid ns init (or by systemd without a pid ns) instead
    of the root. It is then outside the tree, and the next move refuses (its unix socket points outside).
    Here the topmost task of such a session becomes its leader (sid = pgid = its own pid, as if it had
    called setsid itself; manager-27's shape): CRIU then restores it with setsid, needs no helper, and
    nothing is orphaned. Its session stays its own, so a terminal's signals still do not reach it.
    A dead process group leader inside a live session is the same story for pgid. The root's own session
    is never touched (a shell job's session lives outside the tree on purpose, --shell-job handles it).
    Uses crit (shipped with criu); without crit nothing changes and the old behaviour stays.
    """
    pst = os.path.join(img, "pstree.img")
    env = dict(os.environ, PATH=CRIU_PATH)
    if not (os.path.exists(pst) and shutil.which("crit", path=CRIU_PATH)):
        return 0
    # read with our own decoder: `crit decode` took 0.235 s on every restore, with the program frozen,
    # and almost every image has nothing to fix. crit runs only when something must be rewritten.
    try:
        quick = read_pstree(pst)
    except (OSError, ValueError):
        quick = None
    if quick is not None and not _orphans(quick):
        return 0
    r = subprocess.run(["crit", "decode", "-i", pst], capture_output=True, text=True, env=env)
    if r.returncode:
        return 0
    d = json.loads(r.stdout)
    ents = d["entries"]
    by = {e["pid"]: e for e in ents}
    root = next((e for e in ents if not e.get("ppid")), ents[0])

    def topmost(key: str, val: int) -> dict:
        # first task (parents come before children in pstree.img) whose parent is not in the same group
        return next(e for e in ents if e[key] == val and by.get(e.get("ppid"), {}).get(key) != val)

    n = 0
    for sid in sorted({e["sid"] for e in ents} - set(by) - {root["sid"]}):
        lead = topmost("sid", sid)["pid"]
        for e in ents:
            if e["sid"] == sid:
                e["sid"] = lead
                if e["pgid"] == sid or e["pgid"] not in by:
                    e["pgid"] = lead
        n += 1
    for pg in sorted({e["pgid"] for e in ents} - set(by) - {root["pgid"]}):
        lead = topmost("pgid", pg)
        if lead["sid"] != root["sid"] or lead["sid"] in by:
            for e in ents:
                if e["pgid"] == pg and e["sid"] == lead["sid"]:
                    e["pgid"] = lead["pid"]
            n += 1
    if n:
        r = subprocess.run(["crit", "encode", "-o", pst + ".new"], input=json.dumps(d), capture_output=True, text=True, env=env)
        if r.returncode:
            return 0
        os.replace(pst + ".new", pst)
    return n


def restore(spec: dict) -> dict:
    img, stage, log = spec["img"], spec["stage"], spec["img"] + "/restore.log"
    for d in spec.get("mkdirs", []):
        _mkdir_owned(d, int(spec.get("uid", 0)), int(spec.get("gid", -1)))
    os.unshare(os.CLONE_NEWNS)
    sh(["mount", "--make-rprivate", "/"])
    nb = no = 0
    if spec.get("files"):
        # sources live in B's content-addressed store and are never deleted while in use: a source
        # deleted under a bind mount turns into a "ghost" file that a later move cannot dump
        binds, tops = overlay_dirs(spec["files"])
        for i, (anc, files) in enumerate(tops.items()):
            # root-owned and outside the stage dir: the user deletes the stage, while the overlay
            # stays mounted for the life of the restored tree (small: only files B lacks)
            up, wk = f"{spec['ovl']}/{i}/up", f"{spec['ovl']}/{i}/wk"
            os.makedirs(up), os.makedirs(wk)
            for src, f in files:
                rel = os.path.relpath(f, anc)
                os.makedirs(os.path.dirname(os.path.join(up, rel)), exist_ok=True)
                shutil.copy2(src, os.path.join(up, rel))
            sh(["mount", "-t", "overlay", "overlay", "-o", f"lowerdir={anc},upperdir={up},workdir={wk}", anc])
            no += 1
        for src, dst in binds:
            sh(["mount", "--bind", src, dst])
            nb += 1
    for src, dst in spec.get("binds", []):
        sh(["mount", "--bind", src, dst])
    for p in spec.get("hide", []):
        if os.path.exists(p):
            sh(["mount", "-t", "tmpfs", "-o", "size=4k,mode=755", "seethis-hide", p])
    if spec.get("devpts"):
        # CRIU recreates each pty with A's index; B may have it taken. A fresh instance always has it free.
        sh(["mount", "-t", "devpts", "-o", "newinstance,ptmxmode=0666,mode=620,gid=5", "devpts", "/dev/pts"])
        sh(["mount", "--bind", "/dev/pts/ptmx", "/dev/ptmx"])
    if spec.get("netns"):
        fd = os.open(spec["netns"], os.O_RDONLY)
        os.setns(fd, os.CLONE_NEWNET)
        os.close(fd)
    pidfile = img + "/restored.pid"
    adopted = adopt_orphan_sessions(img)
    args = list(spec.get("args", []))
    pk = pkeys_wanted(img)
    pk_resume = pk and "--leave-stopped" not in args
    if pk_resume:
        args.append("--leave-stopped")  # nothing may run before its protection keys are back
    cmd = ["criu", "restore", "-d", "-D", img, "-o", log, "--pidfile", pidfile, *_no_plugins(), *args]
    # systemd-run only where systemd is init (its own documented check); a VM/container without it restores plainly
    if spec.get("unit") and shutil.which("systemd-run") and os.path.isdir("/run/systemd/system"):
        cmd = ["systemd-run", "--scope", "--quiet", "--collect", "-u", spec["unit"], *cmd]
    env = dict(os.environ, PATH=CRIU_PATH, **spec.get("env", {}))
    t0 = time.time()
    host_pid = None
    if spec.get("pidns", True):
        # always: CRIU recreates A's pids, which are free in a fresh pid ns whatever runs on B
        rc, err, host_pid = restore_in_new_pidns(_criu_only(cmd), env, pidfile, spec.get("adopt_tty"),
                                                 int(spec.get("uid", 0)), int(spec.get("gid", -1)))
        r = subprocess.CompletedProcess(cmd, rc, "", err)
    elif spec.get("adopt_tty"):
        rc, err = restore_onto_new_pty(cmd, env, spec["adopt_tty"], int(spec["uid"]), int(spec["gid"]))
        r = subprocess.CompletedProcess(cmd, rc, "", err)
    else:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode:
        return {"ok": False, "error": f"criu restore failed ({r.returncode}): {r.stderr.strip()[-300:]}\n{log_errors(log)}"}
    # in a pid ns the pidfile holds the ns pid, which names another process on the host: never use it
    pid = host_pid if spec.get("pidns", True) else int(open(pidfile).read().strip())
    out = {"ok": True, "pid": pid, "criu_s": round(time.time() - t0, 3), "binds": nb, "overlays": no, "sessions_adopted": adopted}
    if pk and pid:
        out.update(pkeys_after_restore(img, pid, pk_resume))
    if host_pid:
        out["pidns"] = True
        out["ns_pid"] = int(open(pidfile).read().strip())
    return out


def _criu_only(cmd: list[str]) -> list[str]:
    """Drop a systemd-run --scope wrapper: in pid ns mode the whole rootops call runs in the scope."""
    return cmd[cmd.index("criu"):] if "criu" in cmd else cmd


def restore_in_new_pidns(cmd: list[str], env: dict, pidfile: str, adopt_tty: str | None = None,
                         uid: int = 0, gid: int = -1) -> tuple[int, str, int | None]:
    """Restore into a fresh PID namespace, for when some of the tree's PIDs are taken here. Inside it the
    tree keeps A's PIDs; its init is a small reaper that lives as long as the tree. Measured first by hand:
    a counter restored this way while its original still held the PID ran on (2026-12-21)."""
    hostproc = os.open("/proc", os.O_RDONLY | os.O_DIRECTORY)  # /proc is remounted for the new ns below
    rfd, wfd = os.pipe()
    mid = os.fork()
    if mid == 0:  # intermediate: unshare, fork the ns init, report its host pid, exit
        try:
            os.close(rfd)
            os.unshare(os.CLONE_NEWPID)
            init = os.fork()
            if init == 0:
                try:
                    os.setsid()
                    # own mount ns before mounting /proc: a local (rollback) restore runs in the host mount ns,
                    # whose /proc must not be replaced
                    os.unshare(os.CLONE_NEWNS)
                    subprocess.run(["mount", "--make-rprivate", "/"], check=True, capture_output=True)
                    subprocess.run(["mount", "-t", "proc", "proc", "/proc"], check=True, capture_output=True)
                    if adopt_tty:
                        # the pty holder is a child of this init (which stays the reaper) and runs criu itself
                        rc, err = restore_onto_new_pty(cmd, env, adopt_tty, uid, gid)
                    else:
                        p = subprocess.run(cmd, capture_output=True, text=True, env=env)
                        rc, err = p.returncode, p.stderr[-300:]
                    os.write(wfd, f"{rc}\n{err}".encode())
                    os.close(wfd)
                    if rc:
                        os._exit(1)
                    dn = os.open(os.devnull, os.O_RDWR)
                    for f in (0, 1, 2):
                        os.dup2(dn, f)
                    while True:  # pid 1: reap orphans until the tree is gone
                        try:
                            os.wait()
                        except ChildProcessError:
                            os._exit(0)
                        except InterruptedError:
                            pass
                except BaseException as e:
                    os.write(wfd, f"97\npid ns init: {e}".encode())
                    os._exit(97)
            os.write(wfd, f"INIT {init}\n".encode())
            os._exit(0)
        except BaseException as e:
            os.write(wfd, f"96\npid ns setup: {e}".encode())
            os._exit(96)
    os.close(wfd)
    os.waitpid(mid, 0)
    buf = b""
    while True:
        d = os.read(rfd, 4096)
        if not d:
            break
        buf += d
    os.close(rfd)
    txt = buf.decode(errors="replace")
    init = None
    if txt.startswith("INIT "):
        first, _, txt = txt.partition("\n")
        init = int(first.split()[1])
    rc_s, _, err = txt.partition("\n")
    try:
        rc = int(rc_s)
    except ValueError:
        rc = 95
    if rc or not init:
        return rc or 95, err, None
    ns_pid = int(open(pidfile).read().strip())
    host = None
    def hread(path: str) -> str:
        try:
            with open(path, opener=lambda p, f: os.open(p, f, dir_fd=hostproc)) as fh:
                return fh.read()
        except OSError:
            return ""

    # Search every descendant of the ns init, not only its children: a shell job is restored under the
    # pty holder (init -> holder -> program). Missing that once returned the ns pid, a different process
    # on the host, and the handover then stopped/continued that stranger (ttyjob, VM batch 2).
    for _ in range(100):
        todo, seen = [init], set()
        while todo and not host:
            p = todo.pop()
            if p in seen:
                continue
            seen.add(p)
            todo += [int(x) for x in hread(f"{p}/task/{p}/children").split()]
            if p != init:
                nsp = next((l.split()[1:] for l in hread(f"{p}/status").splitlines() if l.startswith("NSpid:")), [])
                if len(nsp) >= 2 and int(nsp[-1]) == ns_pid:
                    host = p
        if host:
            break
        time.sleep(0.02)
    if not host:
        os.close(hostproc)
        os.kill(init, signal.SIGKILL)  # ends the whole pid ns: a copy we cannot name must not stay behind
        return 93, f"restored, but its root (ns pid {ns_pid}) was not found under the pid ns init {init}", None
    os.close(hostproc)
    return 0, "", host


def restore_onto_new_pty(cmd: list[str], env: dict, sock: str, uid: int, gid: int) -> tuple[int, str]:
    """A shell job (a program started in a terminal on A) gets a new terminal on B: a fresh pty whose
    master a seethis term holder keeps, attachable with `seethis term attach`.

    The holder must be the session leader that owns the pty: criu --shell-job puts the restored tasks
    into criu's own session, and if criu led that session, its exit would SIGHUP the job (seen in the
    first try). So a child becomes the session leader, takes the pty as its controlling terminal, runs
    criu as its own child, then drops to the user and execs the holder (same pid, still the leader).
    """
    import fcntl
    import pwd
    import termios
    rfd, wfd = os.pipe()
    hp = os.fork()
    if hp == 0:
        try:
            os.close(rfd)
            os.setsid()
            master, slave = os.openpty()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
            # Subreaper, so the job reparents to us (same session) when criu exits, not to the pid ns init
            # (outside the session). Otherwise its process group is orphaned while it is stopped (restored
            # --leave-stopped until A commits), and the kernel kills it with SIGHUP (POSIX orphaned
            # process group rule; criu warns "Stopped and detached shell job will get SIGHUP from OS").
            # The flag survives the exec into the holder below.
            import ctypes
            ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
            p = subprocess.run([*cmd, "--shell-job"] if "--shell-job" not in cmd else cmd,
                               stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env, text=True)
            os.write(wfd, f"{p.returncode}\n{p.stderr[-300:]}".encode())
            os.close(wfd)
            os.close(slave)
            if p.returncode:
                os._exit(1)
            pw = pwd.getpwuid(uid)
            os.setgroups(os.getgrouplist(pw.pw_name, gid))
            os.setgid(gid)
            os.setuid(uid)
            os.set_inheritable(master, True)  # openpty fds are close-on-exec; the exec must keep the master
            if master != 3:
                os.dup2(master, 3)
                os.close(master)
            dn = os.open(os.devnull, os.O_RDWR)
            for f in (0, 1, 2):
                os.dup2(dn, f)
            os.makedirs(os.path.dirname(sock), mode=0o700, exist_ok=True)
            term_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "term.py")
            os.execv("/usr/bin/python3", ["/usr/bin/python3", "-I", term_py, "holder", sock, "--adopt-fd", "3"])
        except BaseException as e:
            try:
                os.write(wfd, f"99\nholder setup: {e}".encode())
            except OSError:
                pass
            os._exit(99)
    os.close(wfd)
    out = b""
    while True:
        d = os.read(rfd, 4096)
        if not d:
            break
        out += d
    os.close(rfd)
    txt = out.decode(errors="replace")
    rc_s, _, err = txt.partition("\n")
    try:
        rc = int(rc_s)
    except ValueError:
        rc = 98
    if rc:
        os.waitpid(hp, 0)
    return rc, err


# criu's GPU plugins (cuda, amdgpu in /usr/lib/criu) are never needed: a tree using the GPU is a blocker at
# inspect. They are not harmless either: the cuda plugin failed a dump on archserver when a child exited
# mid-dump (cuCheckpointProcessGetRestoreThreadId ... CUDA_ERROR_OPERATING_SYSTEM). An empty libdir loads none.
NO_PLUGINS = "/run/seethis-criu-noplugins"


def _no_plugins() -> list[str]:
    os.makedirs(NO_PLUGINS, exist_ok=True)
    return ["-L", NO_PLUGINS]


# ---------------------------------------------------------------- memory protection keys
# CRIU 4.3.1 (and upstream master, checked 2026-12-21) restores each thread's PKRU register but not the
# per-mm pkey allocation: after a restore the kernel considers every key except 0 free, so
# pkey_mprotect(..., key) returns EINVAL. V8 (Chrome, Node, Electron, VS Code) allocates a key at start
# and CHECKs that call, so its processes die with SIGTRAP soon after a restore (found by chrome-a0).
# We read the allocated set on A from the dumped, still stopped tree (allocate every free key, note
# them, free them again: whatever was never handed out is allocated) and allocate exactly that set on
# B before the tree runs. Both by injecting the syscalls with ptrace into the process's main thread.

_PT_GETREGS, _PT_SETREGS, _PT_SINGLESTEP, _PT_DETACH, _PT_SEIZE, _PT_INTERRUPT = 12, 13, 9, 17, 0x4206, 0x4207
_NR_PKEY_ALLOC, _NR_PKEY_FREE = 330, 331
_NKEYS = 16


def _libc():
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.ptrace.restype = ctypes.c_long
    libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
    return libc


def _syscall_insn(pid: int) -> int:
    """Address of a `syscall` instruction (0f 05) in an executable mapping, vdso first."""
    maps = open(f"/proc/{pid}/maps").read().splitlines()
    maps.sort(key=lambda l: "[vdso]" not in l)
    with open(f"/proc/{pid}/mem", "rb", buffering=0) as mem:
        for line in maps:
            f = line.split()
            if len(f) < 2 or "x" not in f[1]:
                continue
            lo, hi = (int(x, 16) for x in f[0].split("-"))
            try:
                mem.seek(lo)
                buf = mem.read(min(hi - lo, 8 << 20))
            except OSError:
                continue
            i = buf.find(b"\x0f\x05")
            if i >= 0:
                return lo + i
    raise OSError(f"no syscall instruction found in {pid}")


def inject(pid: int, calls: list[tuple]) -> list[int]:
    """Run raw syscalls (nr, a1, a2, a3) in pid's main thread; returns their results (negative = -errno).
    The task is seized and interrupted, its registers saved and put back exactly, then it is detached:
    a stopped task stays stopped."""
    import ctypes
    libc = _libc()
    regs_t = ctypes.c_ulonglong * 27  # struct user_regs_struct, x86_64
    RAX, RDX, RSI, RDI, ORIG_RAX, RIP = 10, 12, 13, 14, 15, 16
    if libc.ptrace(_PT_SEIZE, pid, None, None) != 0:
        raise OSError(ctypes.get_errno(), f"ptrace seize {pid}")
    out = []
    try:
        libc.ptrace(_PT_INTERRUPT, pid, None, None)
        os.waitpid(pid, 0x40000000)  # __WALL
        saved = regs_t()
        if libc.ptrace(_PT_GETREGS, pid, None, ctypes.byref(saved)) != 0:
            raise OSError(ctypes.get_errno(), f"getregs {pid}")
        at = _syscall_insn(pid)
        for nr, *args in calls:
            r = regs_t(*saved)
            r[RIP], r[RAX], r[ORIG_RAX] = at, nr, (1 << 64) - 1
            for i, v in zip((RDI, RSI, RDX), args):
                r[i] = v & ((1 << 64) - 1)
            libc.ptrace(_PT_SETREGS, pid, None, ctypes.byref(r))
            # On a task that was group-stopped (criu --leave-stopped, SIGSTOP) the first SINGLESTEP only
            # reports the pending stop and runs nothing: rax still holds the syscall number. That once
            # lost one pkey_alloc per probe, so key 15 looked "held" in every frozen process and every
            # move failed (batch 4). Step until rip is past the instruction.
            for _ in range(4):
                libc.ptrace(_PT_SINGLESTEP, pid, None, None)
                os.waitpid(pid, 0x40000000)
                libc.ptrace(_PT_GETREGS, pid, None, ctypes.byref(r))
                if r[RIP] == at + 2:
                    break
            else:
                raise OSError(f"injected syscall {nr} did not run in {pid}")
            v = r[RAX]
            out.append(v - (1 << 64) if v >= 1 << 63 else v)
        libc.ptrace(_PT_SETREGS, pid, None, ctypes.byref(saved))
    finally:
        libc.ptrace(_PT_DETACH, pid, None, None)
    return out


def pkeys_held(pid: int) -> list[int]:
    """Keys allocated in pid's mm (key 0 excluded). [] if none, or the CPU/kernel has no PKU."""
    got = inject(pid, [(_NR_PKEY_ALLOC, 0, 0, 0)] * (_NKEYS - 1))
    free = [k for k in got if k > 0]
    if free:
        inject(pid, [(_NR_PKEY_FREE, k, 0, 0) for k in free])
    if got and got[0] < 0 and got[0] != -28:  # not ENOSPC: no PKU here
        return []
    return [k for k in range(1, _NKEYS) if k not in free]


def pkeys_used(pid: int) -> set[int]:
    """Keys some mapping of pid carries right now (smaps ProtectionKey)."""
    import re
    try:
        txt = open(f"/proc/{pid}/smaps").read()
    except OSError:
        return set()
    return {int(x) for x in re.findall(r"^ProtectionKey:\s+(\d+)", txt, re.M)} - {0}


def pkeys_take(pid: int, want: list[int]) -> list[int]:
    """Make every key in want allocated in pid's mm; returns the ones still missing. Keys the restored
    mm already holds count as given back: the kernel allocates x86's execute-only key by itself when a
    mapping is PROT_EXEC without PROT_READ, and pkey_alloc can never hand that one out."""
    already = set(pkeys_held(pid))
    want = [k for k in want if k not in already]
    if not want:
        return []
    got = inject(pid, [(_NR_PKEY_ALLOC, 0, 0, 0)] * (_NKEYS - 1))
    extra = [k for k in got if k > 0 and k not in want]
    if extra:
        inject(pid, [(_NR_PKEY_FREE, k, 0, 0) for k in extra])
    have = {k for k in got if k > 0}
    return [k for k in want if k not in have]


def pkeys_record(img: str, host_pids: list[int]) -> dict:
    """On A after the dump (tree still stopped): {image pid: [keys]} into img/pkeys.json."""
    rec, used, err = {}, {}, []
    for p in host_pids:
        try:
            st = open(f"/proc/{p}/status").read()
            nsp = next(l.split()[-1] for l in st.splitlines() if l.startswith("NSpid:"))
            tg = next(l.split()[1] for l in st.splitlines() if l.startswith("Tgid:"))
            if int(tg) != p:
                continue
            keys = pkeys_held(p)
            if keys:
                rec[nsp] = keys
                u = sorted(pkeys_used(p))
                if u:
                    used[nsp] = u
        except (OSError, StopIteration) as e:
            err.append(f"{p}: {e}")
    with open(os.path.join(img, "pkeys.json"), "w") as f:
        json.dump({"pkeys": rec, "used": used, "errors": err}, f)
    return {"processes_with_pkeys": len(rec), "errors": err}


def pkeys_restore(img: str, host_of: dict) -> dict:
    """On B after the restore, tree stopped: give each process its keys back. host_of: image pid -> host
    pid. A missing pkeys.json (older A) is not an error. A key that cannot be given back fails the
    restore only if a mapping carried it on A ("used"): otherwise it was allocated and never used, and
    the program may never need it, so it is reported (pkeys_unrestored) instead."""
    try:
        d = json.load(open(os.path.join(img, "pkeys.json")))
        rec, used = d["pkeys"], d.get("used")
    except (OSError, ValueError, KeyError):
        return {"pkeys": "no record"}
    missing, unrestored = {}, {}
    for ip, keys in rec.items():
        hp = host_of.get(int(ip))
        m = pkeys_take(hp, keys) if hp else keys
        if not m:
            continue
        fatal = [k for k in m if used is None or k in used.get(ip, [])]
        if fatal:
            missing[ip] = fatal
        if set(m) - set(fatal):
            unrestored[ip] = sorted(set(m) - set(fatal))
    out = {"pkeys_restored": len(rec) - len(missing), "pkeys_missing": missing}
    if unrestored:
        out["pkeys_unrestored"] = unrestored
    return out


def _descendants(root: int) -> list[int]:
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        if not os.path.exists(f"/proc/{p}"):
            continue
        out.append(p)
        try:
            todo += [int(k) for t in os.listdir(f"/proc/{p}/task")
                     for k in open(f"/proc/{p}/task/{t}/children").read().split()]
        except OSError:
            pass
    return out


def pkeys_wanted(img: str) -> bool:
    try:
        return bool(json.load(open(os.path.join(img, "pkeys.json")))["pkeys"])
    except (OSError, ValueError, KeyError):
        return False


def pkeys_after_restore(img: str, root_host: int, resume: bool) -> dict:
    """Restored tree is stopped: give back its keys, then SIGCONT it if the caller wanted it running."""
    init, p = None, root_host
    for _ in range(64):
        st = open(f"/proc/{p}/status").read() if os.path.exists(f"/proc/{p}/status") else ""
        nsp = next((l.split()[1:] for l in st.splitlines() if l.startswith("NSpid:")), [])
        if nsp and nsp[-1] == "1" and len(nsp) > 1:
            init = p
            break
        pp = next((int(l.split()[1]) for l in st.splitlines() if l.startswith("PPid:")), 0)
        if pp <= 1:
            break
        p = pp
    host_of = host_pids_under(init, root_host)
    try:
        r = pkeys_restore(img, host_of)
    except OSError as e:
        r = {"pkeys_error": str(e)}
    if resume:
        for hp in host_of.values():
            try:
                os.kill(hp, signal.SIGCONT)
            except ProcessLookupError:
                pass
    return r


def host_pids_under(init: int | None, root_host: int) -> dict:
    """image (ns) pid -> host pid for the restored tree."""
    out, todo = {}, [init or root_host]
    while todo:
        p = todo.pop()
        try:
            st = open(f"/proc/{p}/status").read()
            kids = open(f"/proc/{p}/task/{p}/children").read().split()
        except OSError:
            continue
        nsp = next((l.split()[1:] for l in st.splitlines() if l.startswith("NSpid:")), [])
        if nsp and p != init:
            out[int(nsp[-1])] = p
        todo += [int(k) for k in kids]
    return out


def dump(spec: dict) -> dict:
    img, log = spec["img"], spec["img"] + "/dump.log"
    os.makedirs(img, exist_ok=True)
    cmd = ["criu", "dump", "-t", str(spec.get("ns_root") or spec["pid"]), "-D", img, "-o", log, "--leave-stopped",
           *_no_plugins(), *spec.get("args", [])]
    if "--skip-in-flight" not in cmd:
        cmd.append("--skip-in-flight")  # a half-accepted connection on a listening socket otherwise fails the dump
    # One nsenter for all namespaces: it opens every ns file before entering any. Chained nsenters broke:
    # inside the tree's mount ns /proc belongs to its pid ns, so the next one's /proc/HOSTPID was missing.
    #  net: nsenter, never `ip netns exec` (that also makes a new mount ns and the dump trips over host mounts)
    #  mount: a tree restored here earlier lives in its own mount ns (A's files bound in); -D still points at
    #         our tmpfs, shared because that ns was cloned from ours
    #  pid: nsenter forks after setns(pid), so criu runs as a member of the tree's pid ns and dumps by ns pid
    ns_args = [f"--net={spec['netns']}"] if spec.get("netns") else []
    ns_args += [f"--mount={spec['mntns']}"] if spec.get("mntns") else []
    ns_args += [f"--pid={spec['pidns']}"] if spec.get("pidns") else []
    if ns_args:
        cmd = ["nsenter", *ns_args, *cmd]
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, PATH=CRIU_PATH))
    t1 = time.time()
    uid = int(spec["uid"])
    for d, dirs, files in os.walk(img):
        for x in dirs + files:
            os.chown(os.path.join(d, x), uid, -1)
    os.chown(img, uid, -1)
    if r.returncode:
        return {"ok": False, "error": f"criu dump failed ({r.returncode}):\n{log_errors(log)}", "dump_s": round(t1 - t0, 3)}
    out = {"ok": True, "dump_s": round(t1 - t0, 3)}
    # the tree is still stopped (--leave-stopped): read which protection keys each process holds. A spec
    # without "tree" (chrome-a0's harness copied an older one and silently recorded nothing) gets the
    # root's descendants, read from the host /proc.
    tree = [int(p) for p in spec.get("tree") or []] or _descendants(int(spec["pid"]))
    if tree:
        try:
            out.update(pkeys_record(img, tree))
        except OSError as e:
            out["pkeys_error"] = str(e)
        os.chown(os.path.join(img, "pkeys.json"), uid, -1) if os.path.exists(os.path.join(img, "pkeys.json")) else None
    return out


def local_restore(spec: dict) -> dict:
    """Rollback on A: same machine, so no staging or mount ns needed."""
    img, log = spec["img"], spec["img"] + "/rollback.log"
    pidfile = img + "/rollback.pid"
    adopt_orphan_sessions(img)
    args = list(spec.get("args", []))
    pk = pkeys_wanted(img)
    pk_resume = pk and "--leave-stopped" not in args
    if pk_resume:
        args.append("--leave-stopped")
    cmd = ["criu", "restore", "-d", "-D", img, "-o", log, "--pidfile", pidfile, *_no_plugins(), *args]
    if spec.get("netns"):
        cmd = ["nsenter", f"--net={spec['netns']}", *cmd]
    env = dict(os.environ, PATH=CRIU_PATH)
    if spec.get("binds") or spec.get("hide"):
        # the provider's own mounts, as B's restore gets them: a session's /tmp is a bind of its private
        # run dir, and without it criu finds the host's /tmp (mode 1777, "bad mode") and the rollback of
        # an already killed tree fails (2026-12-21)
        os.unshare(os.CLONE_NEWNS)
        sh(["mount", "--make-rprivate", "/"])
        for src, dst in spec.get("binds", []):
            sh(["mount", "--bind", src, dst])
        for p in spec.get("hide", []):
            if os.path.exists(p):
                sh(["mount", "-t", "tmpfs", "-o", "size=4k,mode=755", "seethis-hide", p])
    if spec.get("pidns", True):
        if spec.get("netns"):
            fd = os.open(spec["netns"], os.O_RDONLY)
            os.setns(fd, os.CLONE_NEWNET)
            os.close(fd)
        rc, err, host = restore_in_new_pidns(_criu_only([c for c in cmd if c != "nsenter" and not c.startswith("--net=")]),
                                             env, pidfile)
        if rc:
            return {"ok": False, "error": f"local criu restore failed: {err} {log_errors(log)}"}
        out = {"ok": True, "pid": host, "pidns": True}
    else:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if r.returncode:
            return {"ok": False, "error": f"local criu restore failed: {log_errors(log)}"}
        out = {"ok": True, "pid": int(open(pidfile).read().strip())}
    if pk and out["pid"]:
        out.update(pkeys_after_restore(img, out["pid"], pk_resume))
    return out


def _hostport(a: str) -> tuple:
    import ipaddress
    h, _, port = a.rpartition(":")
    return ipaddress.ip_address(h.strip("[]")), int(port)


def repair_off(pids: list[int], want: set) -> list[str]:
    """Take the tree's locked TCP sockets out of repair mode.

    criu dump puts every established socket in TCP_REPAIR mode to read its queues and, with
    --leave-stopped, leaves it there (only a restore switches it off). A socket in repair mode sends
    nothing, so after a thaw the program's connections time out even with the DROP rules gone (measured:
    0 echoes, 12 timeouts in 2.5 s). We reach into the stopped process with pidfd_getfd (root), check the
    socket is one of the tree's connections, and set TCP_REPAIR off as criu itself does on restore."""
    import ctypes
    import ipaddress
    import socket
    libc = ctypes.CDLL(None, use_errno=True)
    SYS_pidfd_getfd, TCP_REPAIR, TCP_REPAIR_OFF = 438, 19, 0
    done = []
    for pid in pids:
        try:
            pfd = os.pidfd_open(pid)
        except OSError:
            continue
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                try:
                    if not os.readlink(f"/proc/{pid}/fd/{fd}").startswith("socket:"):
                        continue
                except OSError:
                    continue
                n = libc.syscall(SYS_pidfd_getfd, pfd, int(fd), 0)
                if n < 0:
                    continue
                try:
                    sk = socket.socket(fileno=n)
                except OSError:
                    os.close(n)
                    continue
                try:
                    if sk.type != socket.SOCK_STREAM or sk.family not in (socket.AF_INET, socket.AF_INET6):
                        continue
                    lo, re_ = sk.getsockname(), sk.getpeername()
                    key = (ipaddress.ip_address(lo[0]), lo[1], ipaddress.ip_address(re_[0]), re_[1])
                    if key in want:
                        sk.setsockopt(socket.IPPROTO_TCP, TCP_REPAIR, TCP_REPAIR_OFF)
                        done.append(f"repair off: pid {pid} fd {fd} {lo[0]}:{lo[1]} -> {re_[0]}:{re_[1]}")
                except OSError:
                    pass
                finally:
                    sk.detach()
                    os.close(n)
        finally:
            os.close(pfd)
    return done


def criu_rules(pre: list[str], env: dict) -> list[tuple]:
    """CRIU's iptables lock rules: (tool, rule args, key) with key = (local ip, port, remote ip, port) of
    the socket the rule locks (OUTPUT: -s side is the socket's; INPUT: the -d side is)."""
    import ipaddress
    out = []
    for tool in ("iptables", "ip6tables"):
        r = subprocess.run(pre + [tool, "-w", "-S"], capture_output=True, text=True, env=env)
        for line in r.stdout.splitlines():
            if "0xc114" not in line.lower() or not line.startswith("-A "):
                continue
            f = line.split()
            try:
                g = {k: f[f.index(k) + 1] for k in ("-s", "-d", "--sport", "--dport")}
                src = (ipaddress.ip_network(g["-s"]).network_address, int(g["--sport"]))
                dst = (ipaddress.ip_network(g["-d"]).network_address, int(g["--dport"]))
            except (ValueError, KeyError):
                continue
            key = src + dst if f[1] == "OUTPUT" else dst + src
            out.append((tool, f[1:], key))
    return out


def _isk_addr(v: list):
    """An inet socket address from crit: a string with --pretty, else 1 (v4) or 4 (v6) u32 in network
    byte order as read little-endian (16777343 is 127.0.0.1)."""
    import ipaddress
    import struct
    if isinstance(v[0], str):
        return ipaddress.ip_address(v[0])
    return ipaddress.ip_address(struct.pack(f"<{len(v)}I", *v))


def sweep(spec: dict) -> dict:
    """Delete CRIU lock rules whose socket no longer exists here (and no hibernate image holds it).

    Every dump of a tree with TCP adds two DROP rules per connection; only a restore on the same machine
    removes them. A move's A side (before 2026-12-21), a crashed move, or any manual criu run leaves them
    behind, and each one silently drops a future connection that happens to reuse that address/port
    pair. A frozen tree's sockets still exist, so a move in progress keeps its rules. spec: netns
    (optional), keep [[local, remote], ...] (hibernated images), dry_run."""
    import ipaddress
    pre = ["nsenter", f"--net={spec['netns']}"] if spec.get("netns") else []
    env = dict(os.environ, PATH=CRIU_PATH)
    live = set()
    r = subprocess.run(pre + ["ss", "-tanH"], capture_output=True, text=True, env=env)
    for line in r.stdout.splitlines():
        f = line.split()
        if len(f) >= 5:
            try:
                (lh, lp), (rh, rp) = _hostport(f[3]), _hostport(f[4])
                live.add((lh, lp, rh, rp))
            except ValueError:
                pass
    keep = set()
    for img in spec.get("keep_images", []):
        fi = os.path.join(img, "files.img")
        if not os.path.exists(fi):
            continue
        r = subprocess.run(["crit", "decode", "-i", fi], capture_output=True, text=True, env=env)
        try:
            for e in json.loads(r.stdout)["entries"]:
                k = e.get("isk") or {}
                if k.get("proto") in ("TCP", 6) and k.get("src_addr") and k.get("dst_addr"):
                    keep.add((_isk_addr(k["src_addr"]), k["src_port"], _isk_addr(k["dst_addr"]), k["dst_port"]))
        except (ValueError, KeyError, IndexError):
            # an image we cannot read: keep every rule rather than break a hibernated program
            return {"ok": False, "error": f"cannot read {fi}; nothing removed"}
    for loc, rem in spec.get("keep", []):
        try:
            keep.add(_hostport(loc) + _hostport(rem))
        except ValueError:
            pass
    stale = [(t, a, k) for t, a, k in criu_rules(pre, env) if k not in live and k not in keep]
    n = 0
    if not spec.get("dry_run"):
        for tool, args, _ in stale:
            n += subprocess.run(pre + [tool, "-w", "-D", *args], capture_output=True, env=env).returncode == 0
    total = len(criu_rules(pre, env))
    return {"ok": True, "stale": len(stale), "removed": n, "left": total}


def unlock(spec: dict) -> dict:
    """Undo CRIU's network lock for a tree that is thawed (or killed) instead of restored.

    criu dump --tcp-established locks each connection. CRIU 4.3's default method is iptables: two DROP
    rules per connection (INPUT and OUTPUT, matching its 4-tuple, everything not marked 0xC114), in the
    tree's net namespace. They stay after --leave-stopped, and only a criu restore removes them. So after
    a thaw the program's connections hang until they time out. The nftables method (--network-lock
    nftables) uses one table CRIU-<root pid as criu saw it> instead. Until 2026-12-21 this only knew the
    nftables form and removed nothing; 88 stale rules had piled up on archserver.
    spec: conns [[local, remote], ...] (the tree's established TCP), netns (optional), pids (root pid as
    host and as ns pid, for the nftables form).
    """
    pre = ["nsenter", f"--net={spec['netns']}"] if spec.get("netns") else []
    env = dict(os.environ, PATH=CRIU_PATH)
    want = set()
    for loc, rem in spec.get("conns", []):
        try:
            (lh, lp), (rh, rp) = _hostport(loc), _hostport(rem)
        except ValueError:
            continue
        want |= {(lh, lp, rh, rp), (rh, rp, lh, lp)}
    gone = []
    for tool in ("iptables", "ip6tables"):
        r = subprocess.run(pre + [tool, "-w", "-S"], capture_output=True, text=True, env=env)
        for line in r.stdout.splitlines():
            if "0xc114" not in line.lower() or not line.startswith("-A "):
                continue
            f = line.split()
            try:
                g = {k: f[f.index(k) + 1] for k in ("-s", "-d", "--sport", "--dport")}
                import ipaddress
                key = (ipaddress.ip_network(g["-s"]).network_address, int(g["--sport"]),
                       ipaddress.ip_network(g["-d"]).network_address, int(g["--dport"]))
            except (ValueError, KeyError):
                continue
            if key in want:
                d = subprocess.run(pre + [tool, "-w", "-D", *f[1:]], capture_output=True, text=True, env=env)
                if d.returncode == 0:
                    gone.append(line)
    gone += repair_off(spec.get("tree", []), want)
    names = {f"CRIU-{p}" for p in spec.get("pids", []) if p} | ({f"CRIU-{spec['pid']}"} if spec.get("pid") else set())
    r = subprocess.run(pre + ["nft", "list", "tables"], capture_output=True, text=True, env=env)
    for line in r.stdout.splitlines():
        f = line.split()
        if len(f) == 3 and f[2] in names:
            subprocess.run(pre + ["nft", "delete", "table", f[1], f[2]], env=env)
            gone.append(line)
    return {"ok": True, "removed": gone}


if __name__ == "__main__":
    verb, path = sys.argv[1], sys.argv[2]
    spec = json.load(open(path))
    try:
        out = {"restore": restore, "dump": dump, "local_restore": local_restore, "unlock": unlock, "sweep": sweep,
               # hib.py (hibernate/resume, no pid ns): the same key handling as a move
               "pkeys_record": lambda sp: pkeys_record(sp["img"], [int(x) for x in sp["tree"]]),
               "pkeys_after": lambda sp: dict(pkeys_after_restore(sp["img"], int(sp["pid"]), bool(sp.get("resume"))),
                                              ok=True)}[verb](spec)
    except SystemExit as e:
        out = {"ok": False, "error": str(e)}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out))
