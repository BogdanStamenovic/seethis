"""Files a session holds open in its private /tmp, across a real `seethis send` A -> B -> A.

The session's /tmp is a bind of its run dir's tmp. The mover carries files the tree has open by the path
the tree sees (/tmp/x) and B writes them at that path on its host, not into the session's run dir, so the
restored program (whose /tmp is the run dir's) would not find them. This checks it: the program holds one
file written at start (planned carry) and keeps creating and holding new ones (late files, beam-core
75d77f5). After each move: the move ok, the same program still running and creating, each held file
readable from inside the session with the right content, and nothing of ours in B's host /tmp.

Run on A as the user.  Usage: python3 tests/session/tmpfile_move.py B_HOST B_DIR A_NAME
"""
import json, os, shlex, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from seethis import session as S  # noqa: E402

B, BDIR, ANAME = sys.argv[1:4]
fails = []

APP = r'''
import os, time, sys
tok = os.urandom(4).hex()
held = []
f = open("/tmp/bs-early.txt", "w+"); f.write("early " + tok); f.flush(); held.append(f)
n = 0
while True:
    n += 1
    g = open(f"/tmp/bs-late-{n:04d}.txt", "w+"); g.write(f"late {n} {tok}"); g.flush(); held.append(g)
    held = held[:1] + held[-5:]  # keep the early file and the 5 newest open
    with open("/tmp/bs-state.json.tmp", "w") as s:
        s.write('{"pid": %d, "tok": "%s", "n": %d}' % (os.getpid(), tok, n))
    os.replace("/tmp/bs-state.json.tmp", "/tmp/bs-state.json")
    time.sleep(0.3)
'''


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def on(host, cmd):
    r = subprocess.run(["ssh", host, cmd] if host else ["bash", "-c", cmd], capture_output=True, text=True)
    return r.stdout.strip(), r.stderr.strip()


def inside(host, d, sid, shell):
    """Run a shell line inside the session (its /tmp), return stdout."""
    tag = os.urandom(3).hex()
    out_rel = f"/tmp/bs-out-{tag}"
    on(host, f"{d}/bin/seethis exec {sid} -- /bin/sh -c {shlex.quote(shell + ' > ' + out_rel + ' 2>&1')}")
    time.sleep(0.5)
    rd = f"/run/seethis/sessions/{sid}/run/tmp/bs-out-{tag}"
    out, _ = on(host, f"cat {rd} 2>/dev/null; rm -f {rd}")
    return out


def state(host, d, sid):
    try:
        return json.loads(inside(host, d, sid, "cat /tmp/bs-state.json"))
    except ValueError:
        return {}


def held_ok(host, d, sid, st):
    """Every file the program holds open is readable in its /tmp with the content it wrote."""
    lines = inside(host, d, sid, f"for f in /proc/{st['pid']}/fd/*; do t=$(readlink $f); "
                                 "case $t in /tmp/bs-*.txt) echo \"$t|$(cat $t)\";; esac; done")
    rows = [l.split("|", 1) for l in lines.splitlines() if "|" in l]
    bad = [p for p, c in rows if not c.endswith(st["tok"])]
    return rows, bad


def send(src, src_dir, dst, dst_dir, sid):
    out, err = on(src, f"cd {src_dir} && SEETHIS_REMOTE={dst_dir}/bin/seethis bin/seethis send {dst} "
                       f"--pick session:{sid} --yes --json --no-view")
    try:
        return json.loads(out)
    except ValueError:
        return {"ok": False, "error": (out + err)[-600:]}


os.chdir(os.path.expanduser("~"))
m = S.start(["python3", "-c", APP], name="bs-tmpf")
sid = m["id"]
try:
    time.sleep(2)
    st0 = state("", ROOT, sid)
    check(st0.get("n", 0) > 0, f"A: program running, creating files ({st0})")
    host_tmp_before, _ = on(B, "ls /tmp | grep -c '^bs-' || true")

    o = send("", ROOT, B, BDIR, sid)
    lf = o.get("late_files") or {}
    print("A->B:", {k: o.get(k) for k in ("ok", "freeze_to_running_s", "error")}, "late_files", lf.get("count"), lf.get("paths", [])[:3])
    check(o.get("ok"), f"send A -> {B}")
    if o.get("ok"):
        time.sleep(1.5)
        st1 = state(B, BDIR, sid)
        check(st1.get("pid") == st0.get("pid") and st1.get("tok") == st0.get("tok") and st1.get("n", 0) > st0["n"],
              f"{B}: same program, still creating files ({st1})")
        if st1:
            rows, bad = held_ok(B, BDIR, sid, st1)
            check(rows and not bad, f"{B}: {len(rows)} held /tmp files readable inside the session with their content (bad: {bad})")
            check(any(p == "/tmp/bs-early.txt" for p, _ in rows), f"{B}: the file written at start is there")
        host_tmp_after, _ = on(B, "ls /tmp | grep -c '^bs-' || true")
        check(host_tmp_after == host_tmp_before, f"{B}: nothing written to the host's /tmp ({host_tmp_before} -> {host_tmp_after})")

        o2 = send(B, BDIR, ANAME, ROOT, sid)
        print("B->A:", {k: o2.get(k) for k in ("ok", "freeze_to_running_s", "error")}, "late_files", (o2.get("late_files") or {}).get("count"))
        check(o2.get("ok"), f"send {B} -> A")
        if o2.get("ok"):
            time.sleep(1.5)
            st2 = state("", ROOT, sid)
            check(st2.get("tok") == st0.get("tok") and st2.get("n", 0) > st1.get("n", 0), f"A again: same program, still creating ({st2})")
            rows, bad = held_ok("", ROOT, sid, st2)
            check(rows and not bad, f"A again: {len(rows)} held files readable (bad: {bad})")
finally:
    for host, d in (("", ROOT), (B, BDIR)):
        out, _ = on(host, f"{d}/bin/seethis sessions")
        if sid in out:
            on(host, f"{d}/bin/seethis stop {sid}")
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(1 if fails else 0)
