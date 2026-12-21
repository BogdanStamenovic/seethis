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
