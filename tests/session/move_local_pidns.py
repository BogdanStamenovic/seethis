"""PID collisions (root): dump a GUI session with --leave-running, so all its pids stay taken
on this machine, then restore a second copy from the image inside a fresh pid namespace, and
check the copy runs and answers; then move the COPY again (dump with criu entered into its pid
and mount namespaces) to prove the second hop works. Usage: sudo python3 move_local_pidns.py"""
import json, os, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src")); sys.path.insert(0, HERE)
from seethis import session as S
import _cycle as C
IMG, IMG2 = "/dev/shm/bs-img-pid1", "/dev/shm/bs-img-pid2"
def st(ip):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.3)
    for _ in range(60):
        try: s.sendto(b"s", (ip, 47201)); return json.loads(s.recv(4096))
        except OSError: time.sleep(0.1)
m = S.start(["python3", os.path.join(HERE, "tkstate.py")], gui=True, name="pidns", geometry="640x400")
ip = m["ns_ip"]; time.sleep(2); a = st(ip)
prov = S.SessionProvider(); t = [x for x in prov.discover() if x.meta["id"] == m["id"]][0]
subprocess.run(["rm", "-rf", IMG, IMG2]); os.makedirs(IMG); os.makedirs(IMG2)
t.criu_dump_args.append("--leave-running")
r = C.dump(t, IMG); print("dump (leave running)", r.returncode)
S.stop(m["id"]); time.sleep(1.5)   # stop the original, but its pids may be reused; occupy them on purpose:
blockers = []
for p in t.meta["pids"]:
    try:
        open("/proc/sys/kernel/ns_last_pid", "w").write(str(p - 1))
        q = subprocess.Popen(["sleep", "300"])
        blockers.append(q)
    except OSError:
        pass
print("pids now taken by sleep:", [q.pid for q in blockers], "wanted", t.meta["pids"])
S.teardown(m["id"]); time.sleep(0.3)
extra = prov.prepare_restore(json.loads(json.dumps(t.meta)))
r0 = C.restore(t, extra, IMG); print("plain restore with pids taken: rc", r0.returncode, "(expected to fail)")
S.teardown(m["id"]); extra = prov.prepare_restore(json.loads(json.dumps(t.meta)))
r, hp = C.restore_pidns(t, extra, IMG); print("pidns restore rc", r.returncode, "host pid", hp)
b = st(ip); print("A:", a["token"], a["pid"], a["n"], "| copy:", b and (b["token"], b["pid"], b["n"]))
ok1 = bool(b) and b["token"] == a["token"] and b["pid"] == a["pid"]
# second hop: dump the copy from inside its pid + mount namespaces
time.sleep(1)
r = subprocess.run(["nsenter", f"--net=/run/netns/{t.meta['netns']}", f"--mount=/proc/{hp}/ns/mnt", f"--pid=/proc/{hp}/ns/pid",
                    "criu", "dump", "-t", str(t.root_pid), "-D", IMG2, "-o", "dump.log", "-v4",
                    *[x for x in t.criu_dump_args if x != "--leave-running"]])
print("second dump rc", r.returncode)
if r.returncode: os.system(f"grep Error {IMG2}/dump.log | tail -5")
S.teardown(m["id"]); extra = prov.prepare_restore(json.loads(json.dumps(t.meta)))
r, hp2 = C.restore_pidns(t, extra, IMG2); c = st(ip)
print("second restore rc", r.returncode, "host pid", hp2, "| copy2:", c and (c["token"], c["pid"], c["n"]))
ok = ok1 and r.returncode == 0 and bool(c) and c["token"] == a["token"] and c["n"] > b["n"]
for q in blockers: q.kill()
subprocess.run(["rm", "-rf", IMG, IMG2])
if hp2: os.kill(hp2, 15)
time.sleep(1); S.teardown(m["id"])
print("PASS" if ok else "FAIL"); sys.exit(0 if ok else 1)
