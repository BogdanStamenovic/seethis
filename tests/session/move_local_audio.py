"""Local move of an --audio session (root): tone.py plays through the in-session PulseAudio,
whose tunnel goes to the host. Dump, delete the plumbing, recreate it from meta, restore, then
check the stream continues (frames grow, same pid/token) and the host hears it again.
Usage: sudo SEETHIS_NS_PREFIX=bs python3 tests/session/move_local_audio.py"""
import json, os, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
from seethis import session as S
IMG = "/dev/shm/bs-img-audio"
def st(ip):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.3)
    for _ in range(60):
        try: s.sendto(b"s", (ip, 47203)); return json.loads(s.recv(999))
        except OSError: time.sleep(0.1)
def level(sec=1.0):
    u = os.environ.get("SUDO_USER", "bodas")
    return float(subprocess.run(["sudo", "-u", u, "env", f"XDG_RUNTIME_DIR=/run/user/{os.environ.get('SUDO_UID', '1000')}",
                                 "python3", os.path.join(HERE, "hostlevel.py"), str(sec)], capture_output=True, text=True).stdout)
m = S.start(["python3", os.path.join(HERE, "tone.py")], name="tonemove", audio=True)
ip = m["ns_ip"]; time.sleep(2.5)
a = st(ip); la = level()
prov = S.SessionProvider(); t = [x for x in prov.discover() if x.meta["id"] == m["id"]][0]
prov.pre_dump(t); subprocess.run(["rm", "-rf", IMG]); os.makedirs(IMG)
t0 = time.time()
r = subprocess.run(["nsenter", f"--net={t.meta['netns_path']}", "criu", "dump", "-t", str(t.root_pid), "-D", IMG,
                    "-o", "d.log", "-v4", *t.criu_dump_args])
print(f"dump rc={r.returncode} {time.time() - t0:.3f}s")
if r.returncode: os.system(f"grep Error {IMG}/d.log | tail -5"); sys.exit(1)
silent = level(0.5)
S.teardown(m["id"]); time.sleep(0.3)
extra = prov.prepare_restore(json.loads(json.dumps(t.meta)))
r = subprocess.run(["nsenter", f"--net={extra['netns']}", "criu", "restore", "-d", "-D", IMG, "-o", "r.log", "-v4",
                    *t.criu_restore_args])
t1 = time.time(); print(f"restore rc={r.returncode}")
if r.returncode: os.system(f"grep Error {IMG}/r.log | tail -5"); sys.exit(1)
prov.post_restore(t.meta, t.root_pid)
b = st(ip)
heard = None
for i in range(20):
    lv = level(0.25)
    if lv > 1000: heard = time.time() - t1; break
time.sleep(1); c = st(ip); lc = level()
print("A:", a, "level", la, "| frozen level", silent)
print("B:", b, "->", c, "level", lc, f"| sound back {heard and round(heard, 2)} s after restore")
ok = a["tok"] == c["tok"] and a["pid"] == c["pid"] and c["frames"] > b["frames"] >= a["frames"] and la > 1000 and lc > 1000
print("PASS" if ok else "FAIL"); subprocess.run(["rm", "-rf", IMG]); S.stop(m["id"]); sys.exit(0 if ok else 1)
