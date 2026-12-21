"""Dump and restore the way beam-core does it, for the local cycle tests (root): criu dump runs
inside the tree's net and mount namespaces; the restore runs in a private mount namespace with
the provider's binds and hidden paths, inside the netns prepare_restore returned."""
import os, shlex, subprocess

def dump(t, img, log="dump.log"):
    root = t.root_pid
    return subprocess.run(["nsenter", f"--net={t.meta['netns_path']}", f"--mount=/proc/{root}/ns/mnt",
                           "criu", "dump", "-t", str(root), "-D", img, "-o", log, "-v4", *t.criu_dump_args])

def restore(t, extra, img, log="restore.log"):
    lines = ["set -e"]
    for src, dst in extra.get("binds", []):
        lines.append(f"mount --bind {shlex.quote(src)} {shlex.quote(dst)}")
    for h in extra.get("hide", []):
        if os.path.isdir(h):
            lines.append(f"mount -t tmpfs -o size=4k,mode=755 none {shlex.quote(h)}")
    args = " ".join(shlex.quote(a) for a in [*t.criu_restore_args, *extra.get("restore_args", [])])
    lines.append(f"exec nsenter --net={extra['netns']} criu restore -d -D {img} -o {log} -v4 {args}")
    return subprocess.run(["unshare", "-m", "--propagation", "private", "sh", "-c", "\n".join(lines)])


HOLDER = ("import os, signal\n"
          "signal.signal(signal.SIGTERM, signal.SIG_DFL)\n"
          "while True:\n"
          "    try: os.wait()\n"
          "    except ChildProcessError: break\n")


def restore_pidns(t, extra, img, log="restore.log"):
    """Restore inside a fresh pid namespace: the tree keeps its pids, which are always free there.
    A small holder becomes pid 1 (reaps orphans; the namespace lives as long as it does).
    Returns (CompletedProcess, host pid of the restored root or None)."""
    lines = ["set -e"]
    for src, dst in extra.get("binds", []):
        lines.append(f"mount --bind {shlex.quote(src)} {shlex.quote(dst)}")
    for h in extra.get("hide", []):
        if os.path.isdir(h):
            lines.append(f"mount -t tmpfs -o size=4k,mode=755 none {shlex.quote(h)}")
    args = " ".join(shlex.quote(a) for a in [*t.criu_restore_args, *extra.get("restore_args", [])])
    inner = (f"nsenter --net={extra['netns']} criu restore -d -D {img} -o {log} -v4 --pidfile {img}/root.pid {args} "
             f"|| exit 1; exec python3 -c {shlex.quote(HOLDER)}")
    lines.append(f"exec unshare --pid --fork --mount-proc setsid sh -c {shlex.quote(inner)}")
    p = subprocess.Popen(["unshare", "-m", "--propagation", "private", "sh", "-c", "\n".join(lines)],
                         stdin=subprocess.DEVNULL, start_new_session=True)
    import time
    for _ in range(200):
        if p.poll() is not None:
            return subprocess.CompletedProcess(p.args, p.returncode), None
        if os.path.exists(f"{img}/root.pid"):
            break
        time.sleep(0.05)
    nspid = int(open(f"{img}/root.pid").read())
    # find the host pid: a process whose NSpid line ends with nspid, in the holder's pid ns
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            for line in open(f"/proc/{d}/status"):
                if line.startswith("NSpid:"):
                    w = line.split()[1:]
                    if len(w) == 2 and int(w[1]) == nspid and int(w[0]) != nspid or (len(w) == 2 and int(w[1]) == nspid):
                        if os.readlink(f"/proc/{d}/ns/pid") != os.readlink("/proc/self/ns/pid"):
                            return subprocess.CompletedProcess(p.args, 0), int(d)
        except OSError:
            continue
    return subprocess.CompletedProcess(p.args, 0), None
