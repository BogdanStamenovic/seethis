#!/usr/bin/env python3
"""Handover fault injection: break the link at every step of a move and count the copies afterwards.

For each step a counter is moved A -> B with SEETHIS_FAULT set; afterwards exactly one copy must run
(on the side the protocol says owns it), no copy may be left stopped, and the running one must keep
counting from where it was. "resolve-unreachable" additionally makes the out-of-band ask fail: then A's
copy must stay frozen (0 running, nothing forked), and `seethis resolve` must finish the move later.

Env: E2E_B (default seethis-vm), E2E_B_DIR (B's checkout, default $HOME/seethis-dev/beam-core).
Usage: tests/beam/handover.py [CASE ...]
"""
import json
import os
import shlex
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
B = os.environ.get("E2E_B", "seethis-vm")
B_DIR = os.environ.get("E2E_B_DIR", "$HOME/seethis-dev/beam-core")
# per run: two runs at once (a VM batch and a local one, 2026-12-21) shared one dir and one kill
# pattern, so each cleanup() killed the other's counter mid-dump ("Unable to detach from PID")
WD = f"/dev/shm/bc-ho-{os.getpid()}"
PAT = f"^/usr/bin/python3 {WD}/(counter|tcploop).py"

# fault -> who must own the program afterwards
CASES = {
    "none": "B",                              # control: an ordinary move
    "transfer": "A",                          # link dropped mid-image: B cannot have it
    "restore": "A",                           # B reports a failed restore
    "restore-after-criu": "A",                # criu restored it, then B's checks failed: B must remove
                                              # its copy (scope too) before saying so (batch 4 left it running)
    "a-drop-after-image": "A",                # image sent, A drops before B's answer: ask B, abort
    "b-drop-after-restore": "A",              # B restored, drops before replying: B stops it, A aborts
    "a-drop-after-restored": "A",             # A got "restored", drops before deciding: abort
    "a-drop-after-commit": "B",               # A decided and sent commit, drops: ask B, commit
    "b-drop-before-committed": "B",           # B committed, drops before replying: ask B, commit
    "a-drop-before-done": "B",                # everything decided, only "done" lost
    "a-raise-before-commit": "A",             # not a MoveError: still one JSON result, rollback, one copy on A
    "a-raise-after-commit": "B",              # A fails after B confirmed: still a success, nothing thawed
    "b-raise-in-post-commit": "B",            # B's post_commit hook raises: the program runs, move succeeds
    "a-stall-after-restored,b-short-commit-wait": "B",  # B's wait (5 s) runs out: copy kept stopped,
                                                        # then A's late commit (8 s) resumes it
    # "tcp": the program holds a loopback TCP connection (tcploop.py), so a commit runs CRIU's unlock on
    # A. Every committed move with TCP failed A's cleanup with KeyError 'unlock' in batch 7; no case
    # committed one before.
    # rollback by local restore, and that restore fails too: the image must be kept and
    # `seethis restore-kept` must bring the program back here (before 2026-12-21 the image was deleted)
    "restore,a-rollback-fails": "kept",
    "tcp": "B",
    "tcp,a-raise-after-commit": "B",
    "tcp,a-drop-after-commit": "B",           # resolved over a new ssh: a_apply's unlock path
    "a-drop-after-commit,resolve-unreachable": "frozen",  # then `seethis resolve` -> B
    "a-drop-after-image,resolve-unreachable": "frozen",   # then `seethis resolve` -> A
}


def sh(cmd: str, host: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    argv = ["bash", "-c", cmd] if host is None else ["ssh", host, cmd]
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def copies(host: str | None) -> dict:
    """{"running": n, "stopped": n} of the test counter on host (None = here)."""
    out = sh(f"for p in $(pgrep -f {shlex.quote(PAT)}); do awk '{{print $3}}' /proc/$p/stat; done", host).stdout.split()
    return {"running": sum(s in ("R", "S", "D") for s in out), "stopped": sum(s in ("T", "t") for s in out)}


def locks(host: str | None) -> int:
    """CRIU network lock rules (iptables, mark 0xc114) on host: a move must remove every one it adds."""
    r = sh("sudo -n iptables -w -S | grep -ci 0xc114", host)
    return int(r.stdout.strip() or 0)


def last_n(host: str | None) -> int:
    r = sh(f"tail -1 {WD}/out.txt 2>/dev/null", host).stdout.split()
    return int(r[0]) if r else 0


def cleanup() -> None:
    for h in (None, B):
        sh(f"pkill -9 -f {shlex.quote(PAT)}; for i in $(seq 50); do pgrep -f {shlex.quote(PAT)} >/dev/null || break; "
           f"sleep 0.1; done; rm -rf {WD}", h)


def run(case: str, expect: str) -> dict:
    cleanup()
    locks0 = (locks(None), locks(B))
    sh(f"mkdir -p {WD}", B)
    faults = [f for f in case.split(",") if f not in ("none", "tcp")]
    prog = f"tcploop.py {WD}/out.txt 47151" if "tcp" in case.split(",") else f"counter.py {WD}/out.txt"
    sh(f"mkdir -p {WD} && cp {HERE}/{prog.split()[0]} {WD}/ && cd {WD} && "
       f"setsid -f /usr/bin/python3 {WD}/{prog} </dev/null >/dev/null 2>&1")
    for _ in range(50):
        time.sleep(0.1)
        pid = sh(f"pgrep -of {shlex.quote(PAT)}").stdout.strip()
        if pid:
            break
    time.sleep(1.2)
    env = f"SEETHIS_REMOTE={B_DIR}/bin/seethis SEETHIS_BEAM_PORTS=47100-47199 SEETHIS_ATTEMPTS=1"
    if faults:
        env += f" SEETHIS_FAULT={','.join(faults)}"
    if "a-rollback-fails" in faults:
        env += " SEETHIS_ROLLBACK=restore"
    t0 = time.time()
    r = sh(f"cd {REPO} && {env} bin/seethis send {B} --pick tree:{pid} --yes --json", timeout=300)
    took = round(time.time() - t0, 2)
    try:
        res = json.loads(r.stdout)
    except ValueError:
        res = {"ok": None, "error": f"no json: {r.stdout[-200:]} {r.stderr[-300:]}"}
    time.sleep(2.0)
    a, b = copies(None), copies(B)
    out = {"case": case, "expect": expect, "send_ok": res.get("ok"), "send_s": took, "A": a, "B": b,
           "how": (res.get("handover") or {}).get("how") or (res.get("rollback") or {}).get("how"),
           "error": (res.get("error") or "")[:160]}
    if expect == "frozen":
        # A's copy kept frozen; B may already run it (it got the commit) or hold it stopped (pending):
        # never two running
        out["frozen_ok"] = a == {"running": 0, "stopped": 1} and b["running"] <= 1
        rr = sh(f"cd {REPO} && SEETHIS_REMOTE={B_DIR}/bin/seethis bin/seethis resolve {B} {res.get('id')} --json", timeout=200)
        try:
            out["resolve"] = json.loads(rr.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            out["resolve"] = {"error": rr.stderr[-300:]}
        time.sleep(2.0)
        a, b = copies(None), copies(B)
        out["after_resolve"] = {"A": a, "B": b}
        expect = out["resolve"].get("owner", "?")
        want_owner = "B" if case.startswith("a-drop-after-commit") else "A"
        out["resolve_owner_ok"] = expect == want_owner
    if expect == "kept":
        rb = res.get("rollback") or {}
        out["kept"] = rb.get("kept")
        out["nothing_running"] = a["running"] + b["running"] == 0 and a["stopped"] + b["stopped"] == 0
        n0 = last_n(None)
        kid = (rb.get("retry") or "").split()[-1:] or ["?"]
        rk = sh(f"cd {REPO} && bin/seethis restore-kept {kid[0]} --json", timeout=200)
        try:
            out["restore_kept"] = json.loads(rk.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            out["restore_kept"] = {"ok": False, "error": rk.stderr[-300:]}
        time.sleep(1.5)
        a, b = copies(None), copies(B)
        out["after_restore_kept"] = {"A": a, "B": b}
        out["image_gone_after"] = bool(out["kept"]) and not os.path.exists(out["kept"])
        out["resumed_from"] = n0
        out["kept_ok"] = bool(out["kept"] and out["nothing_running"] and out["restore_kept"].get("ok")
                              and out["image_gone_after"] and last_n(None) > n0 > 0)
        expect = "A"
    owner_host = None if expect == "A" else B
    n1 = last_n(owner_host)
    time.sleep(1.5)
    n2 = last_n(owner_host)
    total_running = a["running"] + b["running"]
    out["exactly_one"] = total_running == 1 and a["stopped"] + b["stopped"] == 0
    out["owner_ok"] = (a if expect == "A" else b)["running"] == 1
    out["counting"] = n2 > n1 > 0
    l1 = (locks(None), locks(B))
    out["lock_rules_added"] = [l1[0] - locks0[0], l1[1] - locks0[1]]  # A, B; another agent's dump can race
    out["no_leaked_locks"] = l1[0] <= locks0[0] and l1[1] <= locks0[1]
    # after the commit nothing may turn the move into a failure (manager-27, batch 5)
    out["send_ok_ok"] = (res.get("ok") is True if case.split(",")[-1] in ("a-raise-after-commit", "b-raise-in-post-commit", "none", "tcp")
                         else True)
    # a committed move must leave no warning from retiring A's copy (batch 7: KeyError 'unlock')
    out["warnings"] = [w for w in res.get("warnings") or [] if "SEETHIS_FAULT" not in w]
    out["clean_retire"] = not out["warnings"]
    out["ok"] = bool(out["send_ok_ok"] and out["clean_retire"] and out["exactly_one"] and out["owner_ok"] and out["counting"] and out["no_leaked_locks"]
                     and out.get("frozen_ok", True) and out.get("resolve_owner_ok", True) and out.get("kept_ok", True))
    return out


def main() -> int:
    names = sys.argv[1:] or list(CASES)
    results = []
    try:
        for n in names:
            res = run(n, CASES[n])
            results.append(res)
            print(json.dumps(res), flush=True)
    finally:
        cleanup()
    passed = sum(r["ok"] for r in results)
    print(json.dumps({"summary": f"{passed}/{len(results)} passed"}))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
