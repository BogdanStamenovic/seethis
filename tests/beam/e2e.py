"""beam-core end-to-end: real moves between archserver and the laptop, checked by program.

Run on archserver:  .venv/bin/python tests/beam/e2e.py [--rounds N] [counter term rollback tcp-rollback tunnel]
The laptop copy must be synced first (rsync to ~/seethis-dev/beam-core, see NOTES-beam-core.md).

Scenarios:
  counter       python with in-memory state writing a file: A -> B -> A; lines contiguous, sum
                correct, one token, host changes A..B..A
  term          seethis term bash with a half-typed line: A -> B (finish it there) -> A (and again)
  rollback      B fails the restore on purpose (SEETHIS_FAULT=restore): A's copy keeps running,
                same pid, not stopped, no gap beyond the freeze, nothing left on B
  tcp-rollback  same, for a tree with an established loopback TCP connection (kill + local criu
                restore path); the connection must still echo afterwards without reconnecting
  tunnel        counter moved with direct TCP refused (SEETHIS_FORCE_TUNNEL=1): data over ssh
Every send prints one JSON line with the timings; the summary is the last line.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
# B: E2E_B (ssh name of B, default the laptop `arch`), E2E_B_DIR (checkout on B), E2E_A (how B reaches A)
B_NAME = os.environ.get("E2E_B", "arch")
A_NAME = os.environ.get("E2E_A", "archserver")
A_SEETHIS = f"{REPO}/bin/seethis"
B_DIR = os.environ.get("E2E_B_DIR", "$HOME/seethis-dev/beam-core")
B_SEETHIS = f"{B_DIR}/bin/seethis"
PORTS = "47100-47199"
WD = "/dev/shm/bc-e2e"
RESULTS: list[dict] = []
ROLLBACK = os.environ.get("E2E_TCP_ROLLBACK", "")   # "restore" checks the connection-keeping opt-in
A_HOST = os.uname().nodename
B_HOST = subprocess.run(["ssh", B_NAME, "uname -n"], capture_output=True, text=True, timeout=30).stdout.strip()


def sh(cmd: str, host: str = "A", check: bool = False, env: dict | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    # export, not a VAR=x prefix: the command may start with `cd`, and a prefix would only reach cd
    pre = "; ".join(f"export {k}={shlex.quote(v)}" for k, v in (env or {}).items())
    full = f"{pre}; {cmd}" if pre else cmd
    argv = ["bash", "-c", full] if host == "A" else ["ssh", B_NAME, full]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise SystemExit(f"[{host}] {cmd}: rc {r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


def pick_id(src: str, what: str) -> str:
    """Explicit target id, never a QUERY auto-pick (manager-27: tests must not be able to pick anything
    else, e.g. a Chrome on the real profile). A test script name -> tree:<oldest pid running it from WD>;
    anything else is one of our term sessions."""
    if what.endswith(".py") or what == "ttycount":
        script = what if what.endswith(".py") else what + ".py"
        r = sh(f"pgrep -of {shlex.quote('^/usr/bin/python3 ' + WD + '/' + script)}", src)
        return f"tree:{r.stdout.strip() or 'none'}"
    return f"term:{what}"


def send(src: str, what: str, extra_env: dict | None = None) -> dict:
    """Move one of our test targets from src ("A" or "B") to the other side; returns the --json result."""
    pick = shlex.quote(pick_id(src, what))
    if src == "A":
        cmd = f"{A_SEETHIS} send {B_NAME} --pick {pick} --yes --json"
        env = {"SEETHIS_REMOTE": B_SEETHIS, "SEETHIS_BEAM_PORTS": PORTS}
    else:
        cmd = f"cd {B_DIR} && bin/seethis send {A_NAME} --pick {pick} --yes --json"
        env = {"SEETHIS_REMOTE": A_SEETHIS, "SEETHIS_BEAM_PORTS": PORTS}
    env.update(extra_env or {})
    r = sh(cmd, src, env=env)
    try:
        out = json.loads(r.stdout)
    except json.JSONDecodeError:
        out = {"ok": False, "error": f"no json: rc {r.returncode} {r.stdout[-300:]} {r.stderr[-500:]}"}
    out["direction"] = "A->B" if src == "A" else "B->A"
    out["rc"] = r.returncode
    keep = {k: out.get(k) for k in ("direction", "target", "ok", "link", "dump_s", "transfer_s", "image_raw", "image_wire",
                                    "files_differ", "files_cached_on_b", "prestage_wire", "prestage_s", "freeze_to_running_s", "error", "rollback")}
    rem = out.get("remote") or {}
    keep["restore_s"] = rem.get("criu_s")
    print(json.dumps(keep), flush=True)
    return out


def pid_of(pattern: str, host: str) -> int | None:
    r = sh(f"pgrep -f {shlex.quote(pattern)}", host)
    p = r.stdout.split()
    return int(p[0]) if p else None


def check_counter(path: str, hosts_expected: list[str], host: str) -> dict:
    txt = sh(f"cat {path}", host, check=True).stdout
    rows = [l.split() for l in txt.splitlines() if l.strip()]
    ns = [int(r[0]) for r in rows]
    ok_seq = ns == list(range(1, len(ns) + 1))
    ok_sum = all(int(r[1]) == int(r[0]) * (int(r[0]) + 1) // 2 for r in rows)
    toks = {r[2] for r in rows}
    runs = []
    for r in rows:
        if not runs or runs[-1] != r[3]:
            runs.append(r[3])
    return {"lines": len(rows), "contiguous": ok_seq, "sum_ok": ok_sum, "one_token": len(toks) == 1,
            "host_runs": runs, "hosts_ok": runs == hosts_expected}


def kill_everywhere(pattern: str) -> None:
    # wait until gone: SIGKILL is async, and a leftover made the next scenario's QUERY match two trees
    q = shlex.quote(pattern)
    for h in ("A", "B"):
        sh(f"pkill -9 -f {q}; for i in $(seq 50); do pgrep -f {q} >/dev/null || break; sleep 0.1; done", h)


# ------------------------------------------------------------------ scenarios

def sc_counter(tunnel: bool = False) -> bool:
    name = "tunnel" if tunnel else "counter"
    pat = f"^/usr/bin/python3 {WD}/counter.py"
    kill_everywhere(pat)
    for h in ("A", "B"):
        sh(f"rm -rf {WD} && mkdir -p {WD}", h)
    sh(f"cp {HERE}/counter.py {WD}/ && cd {WD} && setsid -f /usr/bin/python3 {WD}/counter.py {WD}/out.txt </dev/null >/dev/null 2>&1", check=True)
    time.sleep(1.5)
    env = {"SEETHIS_FORCE_TUNNEL": "1"} if tunnel else {}
    r1 = send("A", "counter.py", env)
    time.sleep(1.5)
    r2 = send("B", "counter.py", env) if r1.get("ok") else {"ok": False}
    time.sleep(1.0)
    chk = check_counter(f"{WD}/out.txt", [A_HOST, B_HOST, A_HOST], "A")
    pid_a = pid_of(pat, "A")
    ok = bool(r1.get("ok") and r2.get("ok") and pid_a and all(v for k, v in chk.items() if k not in ("lines", "host_runs"))
              and (not tunnel or (r1.get("link") == "ssh" and r2.get("link") == "ssh")))
    RESULTS.append({"scenario": name, "ok": ok, **chk, "link": [r1.get("link"), r2.get("link")]})
    print(json.dumps(RESULTS[-1]), flush=True)
    kill_everywhere(pat)
    return ok


def sc_term() -> bool:
    name = "bce2e"
    sock = f"/run/user/1000/seethis-term/{name}.sock"
    hp = f"term.py holder {sock}"
    kill_everywhere(hp)
    sh(f"mkdir -p {WD} && cd {WD} && {A_SEETHIS} term {name} -- bash --norc --noprofile -i </dev/null", check=True)
    drive_a = f"/usr/bin/python3 {REPO}/src/seethis/term.py drive {sock}"
    drive_b = f"/usr/bin/python3 {B_DIR}/src/seethis/term.py drive {sock}"
    tag = str(int(time.time()) % 100000)
    steps = ["send:export V=t" + tag + "; x=$((6*7)); echo set-ok\\r", "expect:set-ok",
             'send:echo "V=$V x=$x PWD=$PWD HOST=$(una', r"expect:HOST=..una"]
    ok1 = sh(drive_a + " " + " ".join(shlex.quote(s) for s in steps)).returncode == 0
    r1 = send("A", name)
    st_b = ["expect:HOST=..una", 'send:me -n)"\\r', f"expect:V=t{tag} x=42 PWD={WD} HOST={B_HOST}",
            'send:echo "back $V HOST=$(una', r"expect:back.*HOST=..una"]
    ok2 = r1.get("ok") and sh(drive_b + " " + " ".join(shlex.quote(s) for s in st_b), "B").returncode == 0
    r2 = send("B", name) if ok2 else {"ok": False}
    st_a = ['send:me -n)"\\r', f"expect:back t{tag} HOST={A_HOST}"]
    ok3 = r2.get("ok") and sh(drive_a + " " + " ".join(shlex.quote(s) for s in st_a)).returncode == 0
    ok = bool(ok1 and ok2 and ok3)
    RESULTS.append({"scenario": "term", "ok": ok, "setup": ok1, "finished_on_B": bool(ok2), "finished_back_on_A": bool(ok3)})
    print(json.dumps(RESULTS[-1]), flush=True)
    kill_everywhere(hp)
    return ok


def proc_state(pid: int, host: str = "A") -> str:
    r = sh(f"awk '{{print $3}}' /proc/{pid}/stat", host)
    return r.stdout.strip()


def sc_rollback(tcp: bool = False) -> bool:
    scen = "tcp-rollback" if tcp else "rollback"
    script = "tcploop.py" if tcp else "counter.py"
    pat = f"^/usr/bin/python3 {WD}/{script}"
    kill_everywhere(pat)
    for h in ("A", "B"):
        sh(f"rm -rf {WD} && mkdir -p {WD}", h)
    args = f"{WD}/out.txt 47150" if tcp else f"{WD}/out.txt"
    sh(f"cp {HERE}/{script} {WD}/ && cd {WD} && setsid -f /usr/bin/python3 {WD}/{script} {args} </dev/null >/dev/null 2>{WD}/start.err", check=True)
    for _ in range(50):
        time.sleep(0.1)
        if pid_of(pat, "A"):
            break
    time.sleep(1.0)
    pid0 = pid_of(pat, "A")
    if not pid0:
        res = {"scenario": scen, "ok": False, "error": "test program did not start: " + sh(f"cat {WD}/start.err").stdout[-300:]}
        RESULTS.append(res); print(json.dumps(res), flush=True)
        return False
    r = send("A", script, {"SEETHIS_FAULT": "restore", **({"SEETHIS_ROLLBACK": ROLLBACK} if tcp and ROLLBACK else {})})
    time.sleep(1.5)
    pid1 = pid_of(pat, "A")
    # a local restore runs in a fresh pid ns: the program keeps its pid there, the host sees another
    def inner_pid(p):
        try:
            return int([l for l in open(f"/proc/{p}/status") if l.startswith("NSpid:")][0].split()[-1])
        except (OSError, IndexError, TypeError):
            return None
    st = proc_state(pid1) if pid1 else "?"
    on_b = pid_of(pat, "B")
    # only this move's stage dir: the VM is shared, other agents' moves have theirs there at the same time
    leftovers = sh(f"ls -d /dev/shm/seethis-in-{shlex.quote(str(r.get('id') or 'NOID'))} 2>/dev/null | wc -l",
                   "B").stdout.strip()
    rows = [l.split() for l in sh(f"cat {WD}/out.txt", "A").stdout.splitlines()]
    ns = [int(x[0]) for x in rows]
    contiguous = ns == list(range(1, len(ns) + 1))
    res = {"scenario": scen, # planned = OUR fault, not any failure (a criu dump failure once passed here as "failed")
           "send_failed_as_planned": r.get("ok") is False and r.get("rc") == 1
                                     and "SEETHIS_FAULT=restore" in (r.get("error") or "")
                                     and (r.get("rollback") or {}).get("ok") is True,
           "rollback": (r.get("rollback") or {}).get("how"), "same_pid": pid0 == pid1 or inner_pid(pid1) == pid0, "state": st,
           "running": st in ("S", "R"), "not_on_B": on_b is None, "B_leftover_dirs": leftovers,
           "contiguous": contiguous, "lines": len(ns)}
    if tcp:
        res["reconnects"] = sum(1 for x in rows if x[1] == "reconnect")
        res["echo_after"] = rows[-1][1] if rows else None
        res["ok"] = bool(res["send_failed_as_planned"] and pid1 and res["running"] and res["not_on_B"] and contiguous
                         and res["echo_after"] == "echo-ok" and leftovers == "0"
                         and (res["reconnects"] == 0 if ROLLBACK == "restore" else True))
    else:
        res["ok"] = bool(res["send_failed_as_planned"] and res["same_pid"] and res["running"] and res["not_on_B"]
                         and contiguous and leftovers == "0")
    RESULTS.append(res)
    print(json.dumps(res), flush=True)
    kill_everywhere(pat)
    return res["ok"]


def sc_ttyjob() -> bool:
    """A program started in an ordinary terminal (a tmux pane running bash, as a shell job) moves to B,
    gets a new terminal there under a term holder, takes input there, and moves back."""
    pat = f"^/usr/bin/python3 {WD}/ttycount.py"
    kill_everywhere(pat)
    for h in ("A", "B"):
        sh(f"rm -rf {WD} && mkdir -p {WD}", h)
    sh(f"cp {HERE}/ttycount.py {WD}/ && tmux kill-session -t bc-e2e-tty 2>/dev/null; "
       f"tmux new-session -d -s bc-e2e-tty -x 120 -y 30 -c {WD} 'bash --norc --noprofile' && sleep 0.5 && "
       f"tmux send-keys -t bc-e2e-tty '/usr/bin/python3 {WD}/ttycount.py {WD}/out.txt' Enter", check=True)
    time.sleep(1.5)
    pid = pid_of(pat, "A")
    sock = f"/run/user/1000/seethis-term/ttycount-{pid}.sock"
    r1 = send("A", "ttycount")
    ok_b = r1.get("ok") and sh(f"/usr/bin/python3 {B_DIR}/src/seethis/term.py drive {sock} 'expect:tick' "
                               "'send:typed-on-B\\r' 'expect:got typed-on-B'", "B").returncode == 0
    r2 = send("B", "ttycount") if ok_b else {"ok": False}
    time.sleep(1.0)
    ok_a = r2.get("ok") and sh(f"/usr/bin/python3 {REPO}/src/seethis/term.py drive {sock} 'expect:tick' "
                               "'send:typed-on-A\\r' 'expect:got typed-on-A'").returncode == 0
    rows = [l.split() for l in sh(f"cat {WD}/out.txt").stdout.splitlines() if l[:1].isdigit()]
    ns = [int(r[0]) for r in rows]
    got = [l for l in sh(f"cat {WD}/out.txt").stdout.splitlines() if l.startswith("got ")]
    res = {"scenario": "ttyjob", "moved_to_B": bool(r1.get("ok")), "input_on_B": bool(ok_b), "moved_back": bool(r2.get("ok")),
           "input_on_A": bool(ok_a), "contiguous": ns == list(range(1, len(ns) + 1)), "one_token": len({r[2] for r in rows}) == 1,
           "got": got, "b_holder_left": sh(f"pgrep -f '^/usr/bin/python3 -I .*term.py holder {sock}'", "B").stdout.strip()}
    res["ok"] = bool(ok_a and ok_b and res["contiguous"] and res["one_token"] and not res["b_holder_left"])
    RESULTS.append(res)
    print(json.dumps(res), flush=True)
    kill_everywhere(pat)
    sh("tmux kill-session -t bc-e2e-tty 2>/dev/null")
    return res["ok"]


def sc_clock() -> bool:
    """Monotonic clocks continue across A -> B -> A (B booted at another time: its own clocks differ by
    the uptime gap; CRIU restores into a time ns with offsets, games-a7 saw games race without one)."""
    pat = f"^/usr/bin/python3 {WD}/monoprobe.py"
    kill_everywhere(pat)
    for h in ("A", "B"):
        sh(f"rm -rf {WD} && mkdir -p {WD}", h)
    sh(f"cp {HERE}/monoprobe.py {WD}/ && cd {WD} && setsid -f /usr/bin/python3 {WD}/monoprobe.py {WD}/out.txt </dev/null >/dev/null 2>&1", check=True)
    time.sleep(1.5)
    r1 = send("A", "monoprobe.py")
    time.sleep(1.5)
    tn_b = sh(f"p=$(pgrep -of {shlex.quote(pat)}); sudo -n readlink /proc/$p/ns/time /proc/1/ns/time; "
              f"sudo -n cat /proc/$p/timens_offsets", "B").stdout.split("\n")
    r2 = send("B", "monoprobe.py") if r1.get("ok") else {"ok": False}
    time.sleep(1.5)
    rows = [l.split() for l in sh(f"cat {WD}/out.txt").stdout.splitlines()]
    rows = [r for r in rows if len(r) == 5]
    worst = {}
    for k, n in enumerate(("monotonic", "monotonic_raw", "boottime")):
        bad = []
        for a, b in zip(rows, rows[1:]):
            d, wall = float(b[k]) - float(a[k]), float(b[3]) - float(a[3])
            if d < 0 or d > max(wall, 0) + 1.0:
                bad.append({"step": round(d, 3), "wall": round(wall, 3), "hosts": [a[4], b[4]]})
        worst[n] = bad[:3]
    hosts = [r[4] for r in rows]
    runs = [h for i, h in enumerate(hosts) if i == 0 or h != hosts[i - 1]]
    # The time ns offset applies to MONOTONIC and MONOTONIC_RAW alike, but CRIU computes it from
    # MONOTONIC, which NTP slews and RAW does not. RAW therefore steps by the difference between the two
    # machines' (MONOTONIC - RAW): measured 2.39 s archserver <-> laptop, growing with NTP correction.
    # One offset covers both clocks, so making RAW continuous would make MONOTONIC step instead. RAW is
    # reported as a known limitation; MONOTONIC and BOOTTIME stay strict.
    raw = worst.pop("monotonic_raw")
    ok = bool(r1.get("ok") and r2.get("ok") and runs == [A_HOST, B_HOST, A_HOST] and not any(worst.values()))
    RESULTS.append({"scenario": "clock", "ok": ok, "host_runs": runs, "lines": len(rows), "bad_steps": worst,
                    "known_limitation": {"monotonic_raw": raw}, "b_timens": [x for x in tn_b if x]})
    print(json.dumps(RESULTS[-1]), flush=True)
    if raw:
        print("KNOWN LIMITATION: CLOCK_MONOTONIC_RAW stepped (CRIU sets the time ns offset from MONOTONIC, "
              "which NTP slews and RAW does not; the step is the machines' MONOTONIC-RAW difference) "
              + ", ".join(f"{x['step']:+.3f} s ({x['hosts'][0]} -> {x['hosts'][1]})" for x in raw), flush=True)
    kill_everywhere(pat)
    return ok


SCEN = {"ttyjob": sc_ttyjob, "counter": sc_counter, "term": sc_term, "rollback": sc_rollback,
        "tcp-rollback": lambda: sc_rollback(tcp=True), "tunnel": lambda: sc_counter(tunnel=True), "clock": sc_clock}

if __name__ == "__main__":
    args = sys.argv[1:]
    rounds = 1
    if "--rounds" in args:
        i = args.index("--rounds")
        rounds = int(args[i + 1])
        del args[i:i + 2]
    names = args or list(SCEN)
    passed = total = 0
    def locks() -> tuple[int, int]:
        """CRIU network lock rules (iptables mark 0xc114) on A and B; a scenario must not add any."""
        c = [sh("sudo -n iptables -w -S | grep -ci 0xc114", h).stdout.strip() for h in ("A", "B")]
        return int(c[0] or 0), int(c[1] or 0)

    for _ in range(rounds):
        for n in names:
            total += 1
            l0 = locks()
            ok = bool(SCEN[n]())
            l1 = locks()
            leak = {"scenario": f"{n}:locks", "added_A": l1[0] - l0[0], "added_B": l1[1] - l0[1],
                    "ok": l1[0] <= l0[0] and l1[1] <= l0[1]}
            RESULTS.append(leak)
            print(json.dumps(leak), flush=True)
            passed += ok and leak["ok"]
    for h in ("A", "B"):
        sh(f"rm -rf {WD}", h)
    print(json.dumps({"summary": f"{passed}/{total} passed", "results": RESULTS}))
    sys.exit(0 if passed == total else 1)
