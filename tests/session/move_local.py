"""Local move rehearsal (root): start a GUI session with tkstate.py, type into it over VNC,
dump it with CRIU, tear A's plumbing down, recreate it through the provider's prepare_restore
(as B would), restore, and compare state and screenshots by program.
Usage: sudo SEETHIS_NS_PREFIX=bs python3 tests/session/move_local.py [IMGDIR]"""
import json, os, socket, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))
from seethis import session as S, viewer as V

IMG = sys.argv[1] if len(sys.argv) > 1 else "/dev/shm/bs-img"
here = os.path.dirname(os.path.abspath(__file__))
os.environ["SEETHIS_NO_VIEWER"] = "1"

def udp_state(ip, tries=50):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.3)
    for _ in range(tries):
        try:
            s.sendto(b"state", (ip, 47201)); return json.loads(s.recv(4096))
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("no state reply")

def shot(ip):
    c = V.RFB(m["vnc"]); fb = c.snapshot(); w = c.w; c.close(); return w, fb

def masked(w, fb, top=50):  # the counter label ticks; compare everything below it
    return fb[top * w * 4:]

m = S.start(["python3", os.path.join(here, "tkstate.py")], gui=True, name="tkmove", geometry="800x600",
            dbus=os.environ.get("TEST_DBUS") == "1")
# like Chrome's SingletonSocket: a unix socket bound in a subdirectory of TMPDIR
S.exec_in(m["id"], ["python3", "-c", "import os,socket,tempfile,time; d=tempfile.mkdtemp(prefix='sock.'); "
                    "s=socket.socket(socket.AF_UNIX); s.bind(d+'/S'); s.listen(); time.sleep(1e9)"])
if m["dbus"]:
    S.exec_in(m["id"], ["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames"])
ip = m["ns_ip"]; print("started", m["id"], ip, "pid", m["pid"])
st0 = udp_state(ip); time.sleep(1.5)  # window mapped and focused
c = V.RFB(m["vnc"]); c.click(300, 75); time.sleep(0.2); c.type("hello from A 123"); c.close(); time.sleep(0.5)
st1 = udp_state(ip); assert st1["text"] == "hello from A 123", st1
prov = S.SessionProvider()
t = [x for x in prov.discover() if x.meta["id"] == m["id"]][0]
print("target", t.title, "|", t.detail, "| movable", t.movable, t.why_not)
w, fbA = shot(ip); stA = udp_state(ip)
prov.pre_dump(t)
subprocess.run(["rm", "-rf", IMG]); os.makedirs(IMG)
t0 = time.time()
r = subprocess.run(["nsenter", f"--net=/run/netns/{t.meta['netns']}", "criu", "dump", "-t", str(t.root_pid),
                    "-D", IMG, "-o", "dump.log", "-v4", *t.criu_dump_args])
t1 = time.time()
size = sum(os.path.getsize(os.path.join(IMG, f)) for f in os.listdir(IMG))
print(f"dump rc={r.returncode} {t1 - t0:.3f}s image {size / 1e6:.1f} MB")
if r.returncode: os.system(f"grep -E 'Error|Warn' {IMG}/dump.log | tail"); sys.exit(1)
# B side, same machine: forget A's plumbing entirely, then recreate it from meta alone
S.teardown(m["id"]); time.sleep(0.3)
assert not os.path.exists(f"/run/netns/{t.meta['netns']}")
meta = json.loads(json.dumps(t.meta))
t2 = time.time(); extra = prov.prepare_restore(meta); t3 = time.time()
r = subprocess.run(["nsenter", f"--net={extra['netns']}", "criu", "restore", "-d", "-D", IMG,
                    "-o", "restore.log", "-v4", *t.criu_restore_args, *extra.get("restore_args", [])])
t4 = time.time()
print(f"prepare {t3 - t2:.3f}s restore rc={r.returncode} {t4 - t3:.3f}s")
if r.returncode: os.system(f"grep -E 'Error' {IMG}/restore.log | tail"); sys.exit(1)
prov.post_restore(meta, t.root_pid)
stB = udp_state(ip); t5 = time.time()
w2, fbB = shot(ip)
same = {k: stA[k] == stB[k] for k in ("token", "text", "seq", "pid")}
print("state A", stA, "\nstate B", stB)
print("same:", same, "counter advanced:", stB["n"] > stA["n"], f"freeze->state reply {t5 - t0:.3f}s")
diff = sum(1 for a, b in zip(masked(w, fbA), masked(w2, fbB)) if a != b)
print(f"screenshot bytes differing below the label: {diff} of {len(masked(w, fbA))}")
c = V.RFB(m["vnc"]); c.type(" +B"); c.close(); time.sleep(0.4)
print("typing after restore:", udp_state(ip)["text"])
print("sessions:", [(x["id"], x["pid"]) for x in S.all_meta()])
ok = all(same.values()) and stB["n"] > stA["n"] and diff == 0 and udp_state(ip)["text"].endswith("+B")
print("PASS" if ok else "FAIL")
subprocess.run(["rm", "-rf", IMG])
S.stop(m["id"])
sys.exit(0 if ok else 1)
