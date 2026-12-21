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
    cmd = ["criu", "restore", "-d", "-D", img, "-o", log, "--pidfile", pidfile, *spec.get("args", [])]
    # systemd-run only where systemd is init (its own documented check); a VM/container without it restores plainly
    if spec.get("unit") and shutil.which("systemd-run") and os.path.isdir("/run/systemd/system"):
        cmd = ["systemd-run", "--scope", "--quiet", "--collect", "-u", spec["unit"], *cmd]
    env = dict(os.environ, PATH=CRIU_PATH, **spec.get("env", {}))
    t0 = time.time()
    if spec.get("adopt_tty"):
        rc, err = restore_onto_new_pty(cmd, env, spec["adopt_tty"], int(spec["uid"]), int(spec["gid"]))
        r = subprocess.CompletedProcess(cmd, rc, "", err)
    else:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode:
        return {"ok": False, "error": f"criu restore failed ({r.returncode}): {r.stderr.strip()[-300:]}\n{log_errors(log)}"}
    pid = int(open(pidfile).read().strip())
    return {"ok": True, "pid": pid, "criu_s": round(time.time() - t0, 3), "binds": nb, "overlays": no}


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


def dump(spec: dict) -> dict:
    img, log = spec["img"], spec["img"] + "/dump.log"
    os.makedirs(img, exist_ok=True)
    cmd = ["criu", "dump", "-t", str(spec["pid"]), "-D", img, "-o", log, "--leave-stopped", *spec.get("args", [])]
    if "--skip-in-flight" not in cmd:
        cmd.append("--skip-in-flight")  # a half-accepted connection on a listening socket otherwise fails the dump
    if spec.get("netns"):
        # nsenter, never `ip netns exec`: that also makes a new mount ns, and the dump then trips over host mounts
        cmd = ["nsenter", f"--net={spec['netns']}", *cmd]
    if spec.get("mntns"):
        # a tree restored here earlier lives in its own mount ns (A's files bound in): dump from inside it,
        # with -D still pointing at our tmpfs (the private ns was cloned from ours, /dev/shm is shared)
        cmd = ["nsenter", f"--mount={spec['mntns']}", *cmd]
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
    return {"ok": True, "dump_s": round(t1 - t0, 3)}


def local_restore(spec: dict) -> dict:
    """Rollback on A: same machine, so no staging or mount ns needed."""
    img, log = spec["img"], spec["img"] + "/rollback.log"
    pidfile = img + "/rollback.pid"
    cmd = ["criu", "restore", "-d", "-D", img, "-o", log, "--pidfile", pidfile, *spec.get("args", [])]
    if spec.get("netns"):
        cmd = ["nsenter", f"--net={spec['netns']}", *cmd]
    r = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, PATH=CRIU_PATH))
    if r.returncode:
        return {"ok": False, "error": f"local criu restore failed: {log_errors(log)}"}
    return {"ok": True, "pid": int(open(pidfile).read().strip())}


def unlock(spec: dict) -> dict:
    """Drop the nftables tables CRIU leaves behind to keep a dumped tree's TCP
    connections silent. Only tables named CRIU-<pid> for our root pid."""
    name = f"CRIU-{spec['pid']}"
    r = subprocess.run(["nft", "list", "tables"], capture_output=True, text=True)
    gone = []
    for line in r.stdout.splitlines():
        f = line.split()
        if len(f) == 3 and f[2] == name:
            subprocess.run(["nft", "delete", "table", f[1], f[2]])
            gone.append(line)
    return {"ok": True, "removed": gone}


if __name__ == "__main__":
    verb, path = sys.argv[1], sys.argv[2]
    spec = json.load(open(path))
    try:
        out = {"restore": restore, "dump": dump, "local_restore": local_restore, "unlock": unlock}[verb](spec)
    except SystemExit as e:
        out = {"ok": False, "error": str(e)}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out))
