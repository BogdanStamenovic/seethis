"""Move a GUI session to another machine and back-check it by program. Runs on A as the user
(sudo -n for the root parts); B is an ssh host with this repo at REMOTE_DIR and sudo -n.

This is a minimal stand-in for beam-core's mover, so the session runtime can be tested on its
own: mapped files that differ between A and B are pre-staged before the freeze and bind-mounted
over B's in a private mount namespace for the restore (the run3/b3 trick), /dev/dri is covered
with an empty tmpfs there, the image goes as tar | zstd over ssh into B's tmpfs.

Usage: python3 tests/session/move_remote.py B_HOST REMOTE_DIR [--keep]
"""
import hashlib, json, os, shlex, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
from seethis import session as S, viewer as V  # noqa: E402

B, RDIR = sys.argv[1], sys.argv[2]
KEEP = "--keep" in sys.argv
TAG = "bs"
IMG = f"/dev/shm/{TAG}-img"
STAGE = f"/dev/shm/{TAG}-stage"
os.environ.setdefault("SEETHIS_NS_PREFIX", TAG)
T = {}


def mark(k):
    T[k] = time.time()


def ssh(cmd, inp=None, check=True):
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", B, cmd], input=inp, capture_output=True)
    if check and r.returncode:
        raise SystemExit(f"ssh {B} {cmd[:80]}: rc={r.returncode}\n{r.stderr.decode()[-2000:]}")
    return r.stdout.decode()


def udp_state(ip, tries=50):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0.3)
    for _ in range(tries):
        try:
            s.sendto(b"state", (ip, 47201))
            return json.loads(s.recv(4096))
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("no state reply")


def mapped(pids):
    out = set()
    for p in pids:
        r = subprocess.run(["sudo", "-n", "cat", f"/proc/{p}/maps"], capture_output=True, text=True)
        for line in r.stdout.splitlines():
            w = line.split(None, 5)
            if len(w) == 6 and w[5].startswith("/") and not w[5].endswith("(deleted)") \
                    and not w[5].startswith(("/dev/", "/memfd:", "/SYSV", "/run/seethis")):
                out.add(w[5].strip())
    return sorted(out)


def sha(paths):
    out = {}
    for p in paths:
        try:
            out[p] = hashlib.sha256(open(p, "rb").read()).hexdigest()
        except OSError:
            out[p] = None
    return out


# ---- A: start and mutate
home = os.path.expanduser("~")
os.chdir(home)  # the app's cwd must exist on B
m = S.start(["python3", os.path.join(HERE, "tkstate.py")], gui=True, name="tkremote", geometry="800x600")
ip = m["ns_ip"]
print(f"A: session {m['id']} {ip} pid {m['pid']}")
udp_state(ip)
time.sleep(1.5)
c = V.RFB(ip); c.click(300, 75); time.sleep(0.2); c.type(f"typed on {socket.gethostname()}"); c.close()
time.sleep(0.5)
prov = S.SessionProvider()
t = [x for x in prov.discover() if x.meta["id"] == m["id"]][0]
files = mapped(t.meta["pids"])
mark("hash0")
ha = sha(files)
hb = json.loads(ssh("python3 -c " + shlex.quote(
    "import hashlib,json,sys\nout={}\nfor p in json.load(sys.stdin):\n"
    "  try: out[p]=hashlib.sha256(open(p,'rb').read()).hexdigest()\n  except OSError: out[p]=None\n"
    "print(json.dumps(out))"), json.dumps(files).encode()))
need = [p for p in files if ha[p] != hb.get(p)]
mark("hash1")
ssh(f"sudo -n rm -rf {STAGE} {IMG}; mkdir -p {STAGE} {IMG}")
stage_bytes = 0
if need:
    tarz = subprocess.run(f"tar -C / -cf - {' '.join(shlex.quote(p.lstrip('/')) for p in need)} | zstd -3 -q",
                          shell=True, capture_output=True).stdout
    stage_bytes = len(tarz)
    ssh(f"zstd -dq | tar -C {STAGE} -xf -", tarz)
mark("staged")
print(f"A: {len(files)} mapped files, {len(need)} differ on B, pre-staged {stage_bytes / 1e6:.1f} MB "
      f"({T['staged'] - T['hash0']:.2f} s)")
stA = udp_state(ip)
cA = V.RFB(ip); fbA = cA.snapshot(); w = cA.w; cA.close()

# ---- freeze
prov.pre_dump(t)
subprocess.run(["sudo", "-n", "rm", "-rf", IMG]); subprocess.run(["mkdir", "-p", IMG])
mark("freeze")
r = subprocess.run(["sudo", "-n", "nsenter", f"--net=/run/netns/{t.meta['netns']}", "criu", "dump",
                    "-t", str(t.root_pid), "-D", IMG, "-o", "dump.log", "-v4", *t.criu_dump_args])
mark("dumped")
if r.returncode:
    os.system(f"sudo grep -E 'Error' {IMG}/dump.log | tail")
    raise SystemExit("dump failed")
raw = int(subprocess.run(["sudo", "-n", "du", "-sb", IMG], capture_output=True, text=True).stdout.split()[0])
imgz = subprocess.run(f"sudo -n tar -C {IMG} -cf - . | zstd -3 -q -T0", shell=True, capture_output=True).stdout
mark("packed")
ssh(f"zstd -dq | sudo -n tar -C {IMG} -xf -", imgz)
mark("sent")
binds = [[STAGE + p, p] for p in need]
spec = {"meta": t.meta, "root_pid": t.root_pid, "stage": STAGE, "img": IMG, "binds": binds, "restore_args": t.criu_restore_args}
out = ssh(f"cd {RDIR} && SEETHIS_NO_VIEWER=1 sudo -n -E python3 tests/session/restore_b.py", json.dumps(spec).encode(),
          check=False)
mark("restored")
try:
    res = json.loads(out.strip().splitlines()[-1])
except Exception:
    print(out)
    raise SystemExit("B restore failed")
if not res.get("ok"):
    print(json.dumps(res, indent=1))
    # failure rule: A gets its own copy back from the local image
    subprocess.run(["sudo", "-n", "env", "SEETHIS_NS_PREFIX=" + TAG, "python3", "-c",
                    f"import sys; sys.path.insert(0,'{os.path.join(HERE, '..', '..', 'src')}');"
                    f"from seethis import session as S; import json; S.priv_prepare(json.loads({json.dumps(t.meta)!r}))"])
    subprocess.run(["sudo", "-n", "nsenter", f"--net=/run/netns/{t.meta['netns']}", "criu", "restore", "-d",
                    "-D", IMG, *t.criu_restore_args])
    raise SystemExit("restore on B failed; restored locally")
prov.post_send(t)
stB, fbB = res["state"], bytes.fromhex(res["fb"]) if res.get("fb") else b""
same = {k: stA[k] == stB[k] for k in ("token", "text", "seq", "pid")}
diff = sum(1 for a, b in zip(fbA[50 * w * 4:], fbB[50 * w * 4:]) if a != b) if fbB else -1
print(f"B: {json.dumps({k: res[k] for k in ('prepare_s', 'restore_s', 'reply_s', 'typed_after')})}")
print(f"state same: {same}, counter A {stA['n']} -> B {stB['n']}")
print(f"screenshot below the label: {diff} of {len(fbA) - 50 * w * 4} bytes differ")
print(f"times: dump {T['dumped'] - T['freeze']:.3f}s, pack {T['packed'] - T['dumped']:.3f}s, "
      f"send {T['sent'] - T['packed']:.3f}s, B side {T['restored'] - T['sent']:.3f}s, "
      f"freeze -> app answering on B {res['answer_at'] - T['freeze']:.3f}s (two clocks)")
print(f"bytes: image {raw / 1e6:.1f} MB raw, {len(imgz) / 1e6:.1f} MB zstd; pre-staged {stage_bytes / 1e6:.1f} MB")
ok = all(same.values()) and stB["n"] > stA["n"] and diff == 0 and res["typed_after"].endswith(" +B")
print("PASS" if ok else "FAIL")
subprocess.run(["sudo", "-n", "rm", "-rf", IMG])
if not KEEP:
    ssh(f"cd {RDIR} && python3 src/seethis/session.py stop {m['id']}; sudo -n rm -rf {IMG} {STAGE}", check=False)
sys.exit(0 if ok else 1)
