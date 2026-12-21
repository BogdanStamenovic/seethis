#!/usr/bin/env python3
"""Pids after a fresh-pid-ns restore name the right process, and every signal path refuses strangers.

Runs on this machine only (CRIU dump + rootops restore, the same specs a move uses; no second host):
  ttyjob     shell job restored onto a new pty: reported pid's cmdline is the job, not whatever host
             process has the ns pid's number (the bug of VM batch 2)
  daemon     subreaper root + setsid double-forked daemon: reported pid is the root, the daemon is its
             child, and a second dump+restore keeps that (crashpad, chrome-a0)
  refuse     handover._signal refuses a pid outside the move's init and a recorded start time that no
             longer matches (pid reuse); proc.signal_pids skips a stale start
  unlock     a frozen TCP tree thawed after rootops unlock: CRIU's iptables DROP rules are gone and the
             connection carries data again without reconnecting
Needs passwordless sudo and criu. Prints one JSON line per case and a summary; exit 0 if all pass.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "src"))
from seethis.beam import handover, mover, proc  # noqa: E402

PY = os.path.join(REPO, ".venv/bin/python")
W = "/dev/shm/bc-pid"
NOPLUG = ["-L", "/run/seethis-criu-noplugins"]


def sh(cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def pids_of(script: str) -> list[int]:
    return [int(x) for x in sh(f"pgrep -f '^/usr/bin/python3 {W}/{script}'").stdout.split()]


def cmd(p: int) -> str:
    return proc.read(f"/proc/{p}/cmdline").replace("\0", " ").strip()


def start_bg(script: str, *args: str) -> int:
    sh(f"cd {W} && setsid -f /usr/bin/python3 {W}/{script} {' '.join(args)} </dev/null >/dev/null 2>&1")
    for _ in range(50):
        time.sleep(0.1)
        if pids_of(script):
            break
    time.sleep(0.8)
    return min(pids_of(script))


def restore(name: str, args: list[str], tty: str | None = None) -> dict:
    d = f"{W}/{name}"
    spec = {"img": f"{d}/img", "stage": f"{d}/stage", "files": [], "args": args, "binds": [], "hide": [],
            "ovl": f"/dev/shm/seethis-ovl-bcpid{name}", "mkdirs": [], "uid": os.getuid(), "gid": os.getgid(),
            "devpts": bool(tty), "pidns": True}
    if tty:
        spec["adopt_tty"] = tty
    if not os.path.isdir(spec["stage"]):
        os.makedirs(spec["stage"])
    json.dump(spec, open(f"{spec['stage']}/restore.json", "w"))
    r = sh(f"sudo -n {PY} -I {REPO}/src/seethis/beam/rootops.py restore {spec['stage']}/restore.json")
    return json.loads(r.stdout or '{"ok": false}')


def dump(name: str, pid: int, extra: list[str]) -> bool:
    d = f"{W}/{name}/img"
    os.makedirs(d, exist_ok=True)
    return sh(f"sudo -n criu dump -t {pid} -D {d} -o d.log {' '.join(NOPLUG + extra)}").returncode == 0


def dump_ns(name: str, pid: int, extra: list[str]) -> bool:
    """A restored tree: dump it the way a move does (rootops dump, nsenter into its namespaces)."""
    d = f"{W}/{name}/img"
    spec = {"img": d, "pid": pid, "ns_root": proc.ns_pid(pid), "pidns": f"/proc/{pid}/ns/pid",
            "mntns": f"/proc/{pid}/ns/mnt", "uid": os.getuid(), "args": extra}
    json.dump(spec, open(f"{W}/{name}.dump.json", "w"))
    r = sh(f"sudo -n {PY} -I {REPO}/src/seethis/beam/rootops.py dump {W}/{name}.dump.json")
    return '"ok": true' in r.stdout


def kill_ns(pid: int) -> None:
    init = mover.pidns_init(pid)
    if init:
        sh(f"sudo -n kill -9 {init}")


def case_ttyjob() -> dict:
    shutil.copy(f"{HERE}/ttycount.py", W)
    sh("tmux kill-session -t bc-pid 2>/dev/null; tmux new-session -d -s bc-pid -x 100 -y 30 'bash --norc'")
    time.sleep(0.5)
    sh(f"tmux send-keys -t bc-pid '/usr/bin/python3 {W}/ttycount.py {W}/tty.out' Enter")
    time.sleep(1.5)
    orig = min(pids_of("ttycount.py"))
    ok_dump = dump("tty", orig, ["--shell-job"])
    sh("tmux kill-session -t bc-pid")
    sock = f"{os.environ.get('XDG_RUNTIME_DIR', '/tmp')}/seethis-term/bc-pid-tty.sock"
    r = restore("tty", ["--shell-job", "--leave-stopped"], tty=sock)
    pid = r.get("pid") or 0
    init = mover.pidns_init(pid) if pid else None
    res = {"case": "ttyjob", "dumped": ok_dump, "restored": r.get("ok"), "pid": pid,
           "cmdline_ok": f"{W}/ttycount.py" in cmd(pid) if pid else False,
           "ns_pid_differs_from_host": bool(pid) and proc.ns_pid(pid) != pid}
    handover._signal(pid, signal.SIGCONT, init, proc.start(pid))
    time.sleep(0.4)
    d = sh(f"timeout 15 /usr/bin/python3 {REPO}/src/seethis/term.py drive {sock} 'expect:tick' "
           f"'send:pidcheck\\r' 'expect:got pidcheck'")
    res["input_reaches_it"] = d.returncode == 0
    if pid:
        kill_ns(pid)
    res["ok"] = all(res[k] for k in ("dumped", "restored", "cmdline_ok", "input_reaches_it"))
    return res


DAEMON = '''import ctypes, os, sys, time
ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        while True: time.sleep(0.5)
    os._exit(0)
os.wait()
while True: time.sleep(1)
'''


def case_daemon() -> dict:
    open(f"{W}/daemon.py", "w").write(DAEMON)
    root = start_bg("daemon.py")
    res = {"case": "daemon", "dumped": dump("dm1", root, [])}
    r = restore("dm1", [])
    p1 = r.get("pid") or 0
    res["adopted"] = r.get("sessions_adopted")
    res["cmdline_ok"] = f"{W}/daemon.py" in cmd(p1) if p1 else False
    res["daemon_under_root"] = bool(p1) and proc.children(p1) != []
    # second hop: dump the restored tree as a move does, restore again
    os.makedirs(f"{W}/dm2/stage", exist_ok=True)
    res["redumped"] = bool(p1) and dump_ns("dm2", p1, [])
    if p1:
        kill_ns(p1)
        time.sleep(0.3)
    r2 = restore("dm2", [])
    p2 = r2.get("pid") or 0
    res["second_cmdline_ok"] = f"{W}/daemon.py" in cmd(p2) if p2 else False
    res["second_daemon_under_root"] = bool(p2) and proc.children(p2) != []
    if p2:
        kill_ns(p2)
    res["ok"] = all(res[k] for k in ("dumped", "cmdline_ok", "daemon_under_root", "redumped",
                                     "second_cmdline_ok", "second_daemon_under_root"))
    return res


def case_refuse() -> dict:
    open(f"{W}/sleeper.py", "w").write("import time\nwhile True: time.sleep(1)\n")
    victim = start_bg("sleeper.py")
    st = proc.start(victim)
    handover._signal(victim, signal.SIGSTOP, init=os.getppid())  # not under that "init": refused
    time.sleep(0.3)
    a = proc.stat_fields(victim)[2]
    handover._signal(victim, signal.SIGSTOP, start=st + 1)        # stale start (pid reused): refused
    time.sleep(0.3)
    b = proc.stat_fields(victim)[2]
    n = proc.signal_pids([victim], signal.SIGSTOP, {str(victim): st + 1})
    time.sleep(0.3)
    c = proc.stat_fields(victim)[2]
    m = proc.signal_pids([victim], signal.SIGSTOP, {str(victim): st})  # the real one: allowed
    time.sleep(0.3)
    d = proc.stat_fields(victim)[2]
    os.kill(victim, signal.SIGKILL)
    res = {"case": "refuse", "outside_init": a, "stale_start": b, "signal_pids_stale": [n, c], "signal_pids_same": [m, d]}
    res["ok"] = a == "S" and b == "S" and n == 0 and c == "S" and m == 1 and d == "T"
    return res


SRV = '''import socket, sys
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", 47187)); s.listen(); c, _ = s.accept()
while True:
    d = c.recv(100)
    if not d: break
    c.sendall(d)
'''
CLI = '''import socket, sys, time
c = socket.create_connection(("127.0.0.1", 47187)); c.settimeout(1.0)
n = 0
while True:
    n += 1
    c.sendall(b"x")
    try:
        ok = c.recv(1) == b"x"
    except OSError:
        ok = False
    open(sys.argv[1], "a").write(f"{n} {int(ok)} {time.time():.2f}\\n")
    time.sleep(0.2)
'''


def rules_for(port: int) -> int:
    out = sh("sudo -n iptables -w -S").stdout
    return sum(1 for l in out.splitlines() if "0xc114" in l.lower() and f"--sport {port}" in l or
               "0xc114" in l.lower() and f"--dport {port}" in l)


def case_unlock() -> dict:
    open(f"{W}/srv.py", "w").write(SRV)
    open(f"{W}/cli.py", "w").write(CLI)
    start_bg("srv.py")
    cli = start_bg("cli.py", f"{W}/cli.out")
    info = proc.inspect(cli)
    res = {"case": "unlock", "conns": len(info.tcp)}
    os.makedirs(f"{W}/un/img", exist_ok=True)
    res["dumped"] = sh(f"sudo -n criu dump -t {cli} -D {W}/un/img -o d.log --leave-stopped --tcp-established "
                       f"{' '.join(NOPLUG)}").returncode == 0
    res["rules_after_dump"] = rules_for(47187)
    json.dump(mover.unlock_spec(info, cli, None), open(f"{W}/un.json", "w"))
    out = json.loads(sh(f"sudo -n {PY} -I {REPO}/src/seethis/beam/rootops.py unlock {W}/un.json").stdout or "{}")
    res["removed"] = len(out.get("removed", []))
    res["repair_off"] = sum(x.startswith("repair off") for x in out.get("removed", []))
    res["rules_after_unlock"] = rules_for(47187)
    n0 = len(open(f"{W}/cli.out").read().splitlines())
    proc.signal_pids(info.pids, signal.SIGCONT, info.starts)
    time.sleep(2.5)
    lines = open(f"{W}/cli.out").read().splitlines()[n0:]
    res["echoes_after_thaw"] = sum(l.split()[1] == "1" for l in lines)
    res["timeouts_after_thaw"] = sum(l.split()[1] == "0" for l in lines)
    res["ok"] = (res["dumped"] and res["rules_after_dump"] >= 2 and res["rules_after_unlock"] == 0
                 and res["echoes_after_thaw"] >= 5 and res["timeouts_after_thaw"] == 0)
    return res


PK = """import ctypes, mmap, sys, time
libc = ctypes.CDLL(None, use_errno=True); libc.syscall.restype = ctypes.c_long
key = libc.syscall(330, 0, 0)  # pkey_alloc, as V8 does at start
m = mmap.mmap(-1, 4096); addr = ctypes.addressof(ctypes.c_char.from_buffer(m))
while True:
    r = libc.syscall(329, ctypes.c_void_p(addr), 4096, 3, key)  # pkey_mprotect RW with that key
    open(sys.argv[1], "a").write(f"{key} {r} {ctypes.get_errno() if r else 0}\\n"); time.sleep(0.2)
"""


def case_pkeys() -> dict:
    """A process holding a protection key keeps it across dump + restore (CRIU alone loses it: EINVAL)."""
    open(f"{W}/pk.py", "w").write(PK)
    pid = start_bg("pk.py", f"{W}/pk.out")
    os.makedirs(f"{W}/pk/stage", exist_ok=True)
    spec = {"img": f"{W}/pk/img", "pid": pid, "uid": os.getuid(), "args": []}  # no "tree": found from pid
    json.dump(spec, open(f"{W}/pk.dump.json", "w"))
    d = json.loads(sh(f"sudo -n {PY} -I {REPO}/src/seethis/beam/rootops.py dump {W}/pk.dump.json").stdout or "{}")
    res = {"case": "pkeys", "dumped": d.get("ok"), "recorded": d.get("processes_with_pkeys")}
    sh(f"sudo -n kill -9 {pid}")
    time.sleep(0.3)
    r = restore("pk", [])
    res["restored"] = r.get("ok")
    res["pkeys_restored"] = r.get("pkeys_restored")
    n0 = len(open(f"{W}/pk.out").read().splitlines())
    time.sleep(1.5)
    after = [l.split() for l in open(f"{W}/pk.out").read().splitlines()[n0:]]
    res["calls_after"] = len(after)
    res["einval_after"] = sum(1 for l in after if l[2] == "22")
    if r.get("pid"):
        kill_ns(r["pid"])
    res["ok"] = bool(res["dumped"] and res["recorded"] == 1 and res["restored"] and res["pkeys_restored"] == 1
                     and res["calls_after"] >= 4 and res["einval_after"] == 0)
    return res


CASES = {"pkeys": case_pkeys, "ttyjob": case_ttyjob, "daemon": case_daemon, "refuse": case_refuse, "unlock": case_unlock}


def cleanup() -> None:
    for p in pids_of(""):
        sh(f"sudo -n kill -9 {p}")
    sh(f"pgrep -f 'rootops.py restore {W}' | xargs -r sudo -n kill -9")
    time.sleep(0.3)
    sh(f"sudo -n rm -rf {W} /dev/shm/seethis-ovl-bcpid*; rm -f $XDG_RUNTIME_DIR/seethis-term/bc-pid-*.sock")


def main() -> int:
    names = sys.argv[1:] or list(CASES)
    cleanup()
    os.makedirs(W)
    out = []
    try:
        for n in names:
            try:
                r = CASES[n]()
            except Exception as e:
                r = {"case": n, "ok": False, "error": f"{type(e).__name__}: {e}"}
            out.append(r)
            print(json.dumps(r), flush=True)
    finally:
        cleanup()
    passed = sum(bool(r["ok"]) for r in out)
    print(json.dumps({"summary": f"{passed}/{len(out)} passed"}))
    return 0 if passed == len(out) else 1


if __name__ == "__main__":
    sys.exit(main())
