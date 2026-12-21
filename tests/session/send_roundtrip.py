"""End-to-end: a GUI session (tkstate.py) with a network app added via `seethis exec` (netapp.py)
goes A -> B -> A through `seethis send`, and is checked by program on each machine.

Run on A as the user. B must reach A by ssh as A_NAME (for the way back).
Usage: python3 tests/session/send_roundtrip.py B_HOST B_DIR A_NAME
  e.g. on archserver: send_roundtrip.py arch /home/bodas/seethis-dev/beam-session archserver
       on the laptop:  send_roundtrip.py archserver /home/bodas/data/seethis-wt/session arch
"""
import json, os, socket, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from seethis import session as S, viewer as V  # noqa: E402

B, BDIR, ANAME = sys.argv[1:4]
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def probe_local(ip, port, gui=False, typ=None):
    a = ["python3", os.path.join(HERE, "probe.py"), ip, str(port)] + ([m["vnc"]] if gui else []) + ([typ] if typ else [])
    return json.loads(subprocess.run(a, capture_output=True, text=True, check=True,
                                     env=dict(os.environ, PROBE_PNG="/tmp/claude-1000/bs-probe-a.png")).stdout)


def probe_b(ip, port, gui=False, typ=None):
    a = f"PROBE_PNG=/tmp/bs-probe-b.png python3 {BDIR}/tests/session/probe.py {ip} {port}" + (f" {m['vnc']}" if gui else "") + (f" '{typ}'" if typ else "")
    return json.loads(subprocess.run(["ssh", B, a], capture_output=True, text=True, check=True).stdout)


# a virtiofs guest (seethis-vm) can serve stale copies of this checkout: drop its caches first
subprocess.run(["ssh", B, "sync; echo 3 | sudo -n tee /proc/sys/vm/drop_caches >/dev/null"], capture_output=True)
os.chdir(os.path.expanduser("~"))
m = S.start(["python3", os.path.join(HERE, "tkstate.py")], gui=True, name="roundtrip", geometry="800x600")
sid, ip = m["id"], m["ns_ip"]
S.exec_in(sid, ["python3", os.path.join(HERE, "netapp.py")])
print(f"session {sid} at {ip} on {socket.gethostname()}")
probe_local(ip, 47201)
time.sleep(1.5)
c = V.RFB(m["vnc"]); c.click(300, 75); time.sleep(0.2); c.type(f"from {socket.gethostname()}"); c.close()
time.sleep(3)
g0, n0 = probe_local(ip, 47201, gui=True), probe_local(ip, 47202)
print("A before:", g0["state"]["text"], "| net", {k: n0["state"][k] for k in ("dns_ok", "http_ok", "tcp_connects")})

# ---- A -> B
r1 = subprocess.run(["bash", "-c", f"cd {ROOT} && SEETHIS_REMOTE={BDIR}/bin/seethis bin/seethis send {B} "
                     f"--pick session:{sid} --yes --json"], capture_output=True, text=True)
o1 = json.loads(r1.stdout) if r1.stdout.strip().startswith("{") else {"ok": False, "error": r1.stdout + r1.stderr}
print("A->B:", {k: o1.get(k) for k in ("ok", "dump_s", "image_wire", "prestage_wire", "transfer_s", "freeze_to_running_s", "error")})
check(o1.get("ok"), "send A->B ok")
# stdout above was parsed whole, so it held exactly one JSON object. B's post_commit reports where the
# viewer went: "view" (a desktop there) or "view_hint" (headless B, e.g. the VM), carried as after_commit.
ac1 = o1.get("after_commit") or {}
check("view" in ac1 or "view_hint" in ac1, f"A->B: after_commit tells where the window went ({ac1})")
if not o1.get("ok"):
    sys.exit(1)
time.sleep(1)
g1 = probe_b(ip, 47201, gui=True)
n1 = probe_b(ip, 47202)
time.sleep(2.5)
n1b = probe_b(ip, 47202)
g1t = probe_b(ip, 47201, gui=True, typ=" +B")
print(f"B ({g1['host']}):", g1["state"]["text"], "| net", {k: n1b["state"][k] for k in ("dns_ok", "http_ok", "tcp_connects")})
for k in ("token", "seq", "pid", "text"):
    check(g1["state"][k] == g0["state"][k], f"B: GUI app {k} equal")
check(g1["state"]["n"] > g0["state"]["n"], "B: GUI counter kept counting")
check(g1["shot_sha"] == g0["shot_sha"], "B: screenshot below the label identical")
check(g1t["after_type"] == g0["state"]["text"] + " +B", "B: typing works after the move")
for k in ("token", "pid", "udp_sock", "dns_sock"):
    check(n1["state"][k] == n0["state"][k], f"B: net app {k} equal (same sockets)")
check(n1b["state"]["dns_ok"] > n1["state"]["dns_ok"], "B: connected UDP socket keeps getting DNS answers")
check(n1b["state"]["tcp_connects"] > n0["state"]["tcp_connects"], "B: TCP reconnected after the move")
check(n1b["state"]["http_ok"] > n1["state"]["http_ok"], "B: HTTP keeps working over the new connection")

# ---- B -> A
r2 = subprocess.run(["ssh", B, f"cd {BDIR} && SEETHIS_REMOTE={ROOT}/bin/seethis bin/seethis send {ANAME} "
                     f"--pick session:{sid} --yes --json"], capture_output=True, text=True)
o2 = json.loads(r2.stdout) if r2.stdout.strip().startswith("{") else {"ok": False, "error": r2.stdout + r2.stderr}
print("B->A:", {k: o2.get(k) for k in ("ok", "dump_s", "image_wire", "prestage_wire", "transfer_s", "freeze_to_running_s", "error")})
check(o2.get("ok"), "send B->A ok")
ac2 = o2.get("after_commit") or {}
check("view" in ac2 or "view_hint" in ac2, f"B->A: after_commit tells where the window went ({ac2})")
if o2.get("ok"):
    time.sleep(1)
    g2 = probe_local(ip, 47201, gui=True)
    n2 = probe_local(ip, 47202)
    time.sleep(2.5)
    n2b = probe_local(ip, 47202)
    for k in ("token", "seq", "pid"):
        check(g2["state"][k] == g0["state"][k], f"A again: GUI app {k} equal")
    check(g2["state"]["text"] == g0["state"]["text"] + " +B", "A again: text typed on B is there")
    check(g2["state"]["n"] > g1t["state"]["n"] if "state" in g1t else True, "A again: counter kept counting")
    for k in ("token", "pid", "udp_sock", "dns_sock"):
        check(n2["state"][k] == n0["state"][k], f"A again: net app {k} equal")
    check(n2b["state"]["dns_ok"] > n2["state"]["dns_ok"], "A again: DNS over the kept UDP socket")
    check(n2b["state"]["tcp_connects"] > n1b["state"]["tcp_connects"], "A again: TCP reconnected")
    check(n2b["state"]["http_ok"] > n2["state"]["http_ok"], "A again: HTTP works")
    left = subprocess.run(["ssh", B, f"ls /run/seethis/sessions; ip netns"], capture_output=True, text=True).stdout
    check(sid not in left, "B cleaned up its netns and record after sending back")
print(json.dumps({"a_to_b": o1, "b_to_a": o2}, indent=None)[:3000], file=open(f"/tmp/claude-1000/bs-rt-{sid}.json", "w") if os.path.isdir("/tmp/claude-1000") else sys.stderr)
S.stop(sid) if S.find(sid) else None
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(0 if not fails else 1)
