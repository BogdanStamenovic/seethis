"""Local move of a session's TCP (root): loopapp.py (client/server pairs over lo and over the
session's own address) and netapp.py (UDP sockets, keep-alive HTTP to example.com). Dump, delete
the plumbing, recreate it from meta, restore with the provider's args, post_restore, then check
that in-session TCP kept its connections and outside TCP was reset and reconnected.
Usage: sudo SEETHIS_NS_PREFIX=bs python3 tests/session/move_local_net.py"""
import json, os, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
from seethis import session as S
IMG = "/dev/shm/bs-img-net"
def st(ip, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.3)
    for _ in range(60):
        try: s.sendto(b"s", (ip, port)); return json.loads(s.recv(4096))
        except OSError: time.sleep(0.1)
m = S.start(["python3", os.path.join(HERE, "loopapp.py")], name="netmove")
S.exec_in(m["id"], ["python3", os.path.join(HERE, "netapp.py")])
ip = m["ns_ip"]; time.sleep(3)
la, na = st(ip, 47204), st(ip, 47202)
prov = S.SessionProvider(); t = [x for x in prov.discover() if x.meta["id"] == m["id"]][0]
prov.pre_dump(t); subprocess.run(["rm", "-rf", IMG]); os.makedirs(IMG)
t0 = time.time()
r = subprocess.run(["nsenter", f"--net={t.meta['netns_path']}", "criu", "dump", "-t", str(t.root_pid), "-D", IMG,
                    "-o", "d.log", "-v4", *t.criu_dump_args])
t1 = time.time()
if r.returncode: os.system(f"grep Error {IMG}/d.log | tail -5"); sys.exit(1)
time.sleep(float(os.environ.get("FROZEN_S", "2")))
S.teardown(m["id"]); time.sleep(0.3)
extra = prov.prepare_restore(json.loads(json.dumps(t.meta)))
t2 = time.time()
r = subprocess.run(["nsenter", f"--net={extra['netns']}", "criu", "restore", "-d", "-D", IMG, "-o", "r.log", "-v4",
                    *t.criu_restore_args])
t3 = time.time()
if r.returncode: os.system(f"grep Error {IMG}/r.log | tail -8"); sys.exit(1)
prov.post_restore(t.meta, t.root_pid)
t4 = time.time()
time.sleep(3)
lb, nb = st(ip, 47204), st(ip, 47202)
print(f"dump {t1 - t0:.3f}s restore {t3 - t2:.3f}s post_restore {t4 - t3:.3f}s; reset by post_restore: {S.read_meta(m['id']).get('reset_on_restore')}")
for k in ("lo", "own"):
    print(f"  {k}: before {la[k]} after {lb[k]}")
print(f"  http: connects {na['tcp_connects']} -> {nb['tcp_connects']}, errors {na['tcp_errors']} -> {nb['tcp_errors']}, ok {na['http_ok']} -> {nb['http_ok']}")
ok = all(lb[k]["connects"] == 1 and lb[k]["errors"] == 0 and lb[k]["count"] > la[k]["count"] for k in ("lo", "own"))
ok = ok and nb["tcp_connects"] == na["tcp_connects"] + 1 and nb["http_ok"] > na["http_ok"] and lb["pid"] == la["pid"]
print("PASS" if ok else "FAIL"); subprocess.run(["rm", "-rf", IMG]); S.stop(m["id"]); sys.exit(0 if ok else 1)
