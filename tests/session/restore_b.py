"""B side of move_remote.py (root): prepare the session plumbing, restore the image in a private
mount namespace (A's differing files bound over B's, /dev/dri hidden), then check the app.
Reads a JSON spec on stdin, prints one JSON line."""
import json, os, shlex, socket, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))
from seethis import session as S, viewer as V

spec = json.load(sys.stdin)
meta, img = spec["meta"], spec["img"]
res = {"ok": False}
prov = S.SessionProvider()
t0 = time.time()
try:
    extra = prov.prepare_restore(meta)
except Exception as e:
    print(json.dumps({"ok": False, "error": f"prepare: {e}"})); sys.exit()
t1 = time.time()
lines = ["set -e"]
missing_dirs = set()
for src, dst in spec["binds"]:
    if os.path.exists(dst):
        lines.append(f"mount --bind {shlex.quote(src)} {shlex.quote(dst)}")
    else:  # not on B at all: lay A's copy over the whole directory (read-only overlay)
        missing_dirs.add(os.path.dirname(dst))
for d in sorted(missing_dirs):
    lines.append(f"mkdir -p {shlex.quote(d)}")  # only if even the directory is new
    lines.append(f"mount -t overlay overlay -o lowerdir={shlex.quote(spec['stage'] + d)}:{shlex.quote(d)} {shlex.quote(d)}")
for h in extra.get("hide", []):
    if os.path.isdir(h):
        lines.append(f"mount -t tmpfs -o size=4k,mode=755 none {shlex.quote(h)}")
lines.append(f"exec nsenter --net={extra['netns']} criu restore -d -D {img} -o restore.log -v4 "
             + " ".join(shlex.quote(a) for a in spec["restore_args"] + extra.get("restore_args", [])))
r = subprocess.run(["unshare", "-m", "--propagation", "private", "sh", "-c", "\n".join(lines)],
                   capture_output=True, text=True)
t2 = time.time()
res.update(prepare_s=round(t1 - t0, 3), restore_s=round(t2 - t1, 3))
if r.returncode:
    err = subprocess.run(f"grep -E 'Error' {img}/restore.log | tail -8", shell=True, capture_output=True, text=True).stdout
    prov.failed_restore(meta)
    res["error"] = r.stderr[-1500:] + err
    print(json.dumps(res)); sys.exit()
prov.post_restore(meta, spec["root_pid"])
ip = meta["ns_ip"]
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.settimeout(0.3)
st = None
for _ in range(100):
    try:
        u.sendto(b"state", (ip, 47201)); st = json.loads(u.recv(4096)); break
    except OSError:
        time.sleep(0.05)
res["answer_at"] = time.time(); res["reply_s"] = round(res["answer_at"] - t2, 3); res["state"] = st
c = V.RFB(ip); res["fb"] = c.snapshot().hex(); c.close()
c = V.RFB(ip); c.type(" +B"); c.close(); time.sleep(0.5)
u.sendto(b"state", (ip, 47201)); res["typed_after"] = json.loads(u.recv(4096))["text"]
res["sessions"] = [(m["id"], m["pid"]) for m in S.all_meta()]
res["ok"] = st is not None
print(json.dumps(res))
